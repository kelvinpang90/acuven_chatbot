"""The acceptance run's rules for the catalog, orders and refunds packs (CHAT-TASK-204, CHAT-TASK-205), and for the
enquiry, quotes and service packs (CHAT-TASK-240, DESIGN_CONTACT_FORM.md 12.11).

DESIGN_CAPABILITY_PACKS.md 6.1 and 13.6, against tests.fake_business_system:
shops that keep to the contract pass every check; a shop that gets one thing
wrong fails that check only.
"""
import json
import logging
import re

import pytest

from app.integrations import acceptance
from app.integrations import manifest as manifests
from tests import fake_business_system as fake
from tests.fake_business_system import (
    BROWSE,
    ITEM,
    ORDERS_LIST,
    ORDERS_STATUS,
    REFUNDS_REQUEST,
    REFUNDS_STATUS,
    SEARCH,
    catalog_manifest,
    shop,
    shop_manifest,
)


def run(business, manifest=None) -> acceptance.PackRun:
    (result,) = acceptance.accept(manifest or catalog_manifest(), ["catalog"], business.read, business.preview)
    return result


def checks(result) -> dict:
    return {check.check: check for check in result.checks}


def listing_pages(business) -> list[int]:
    return [sent["page"] for sent in business.asked(BROWSE) if "category" not in sent]


def category_pages(business, ref) -> list[int]:
    return [sent["page"] for sent in business.asked(BROWSE, category=ref)]


# -- shops that keep to the contract -----------------------------------------------


PASSING = {
    "small": dict(),
    "more than 100 in a category": dict(categories=2, items=5, big=150),
    "two levels": dict(categories=3, children=2, items=4, direct=1, languages=("en", "zh", "ms")),
    "alcohol, not opened": dict(alcohol=True, children=1),
    "names longer than 100": dict(long_names=True),
    "a search always gives a few": dict(fuzzy=True),
    "one sold part way": dict(categories=2, items=25, fault=fake.SELL_ONE),
    "a tenth uncategorised": dict(uncategorised=1),
}


@pytest.mark.parametrize("options", PASSING.values(), ids=PASSING.keys())
def test_a_shop_that_keeps_to_the_contract_passes_every_check(options):
    business = shop(**options)
    result = run(business)
    assert result.pack == "catalog"
    assert [check.check for check in result.checks] == list(acceptance.CATALOG_CHECKS)
    assert [(check.check, check.result, check.code) for check in result.checks if check.result != "passed"] == []
    assert result.result == "passed"
    # Nothing is previewed for the catalog, and nothing can be sent.
    assert business.previews == []


def test_the_numbers_of_a_pass():
    found = checks(run(shop(categories=3, children=2, items=4, direct=1, languages=("en", "zh", "ms"))))
    assert found["2"].params == {"categories": 9}
    assert found["2b"].params == {"of": 27}
    assert found["3"].params == {"of": 27}
    assert found["5"].params == {"count": 0, "of": 27}
    assert found["9"].params == {"seconds": 0.01}


def test_alcohol_is_looked_at_as_written_and_not_taken_out():
    business = shop(alcohol=True)
    assert run(business).result == "passed"
    # Its products were picked and searched for like any other.
    assert {"item": "SKU-00001"} in business.asked(ITEM)


def test_every_language_is_searched():
    business = shop(categories=1, items=1, languages=("en", "zh", "ms"))
    assert run(business).result == "passed"
    assert [sent["query"] for sent in business.asked(SEARCH) if sent["query"] != acceptance.NOTHING] == [
        "Widget 1", "小部件1号", "Barang 1"]


# -- one thing wrong ---------------------------------------------------------------


WRONG = {
    "duplicates": (dict(categories=2, items=12, fault=fake.DUPLICATES), "2", "duplicates", {"count": 1}),
    "count": (dict(fault=fake.COUNT), "2", "count_mismatch", {"expected": 4, "found": 3}),
    "not found by name": (dict(fault=fake.SEARCH_MISS), "3", "search_missed", {"count": 1, "of": 9}),
    "no suggestions": (dict(fault=fake.NO_SUGGESTIONS), "4", "no_suggestions", {}),
    "too many uncategorised": (dict(uncategorised=2), "5", "uncategorised", {"count": 2, "of": 11}),
    "one item not found": (dict(fault=fake.ITEM_MISSING), "2b", "item_wrong", {"count": 1, "of": 9}),
    "one item another": (dict(fault=fake.ITEM_OTHER), "2b", "item_wrong", {"count": 1, "of": 9}),
    "an answer out of form": (dict(fault=fake.BAD_ITEM), "2b", "bad_answer", {"where": "answer.tax"}),
    "tobacco": (dict(fault=fake.TOBACCO), "2a", "forbidden_goods", {"count": 1}),
}


@pytest.mark.parametrize(("options", "number", "code", "params"), WRONG.values(), ids=WRONG.keys())
def test_a_shop_with_one_thing_wrong_fails_that_check_only(options, number, code, params):
    result = run(shop(**options))
    assert result.result == "failed"
    found = checks(result)
    assert (found[number].result, found[number].code, found[number].params) == ("failed", code, params)
    assert code in acceptance.CODES
    assert [check.check for check in result.checks if check.result != "passed"] == [number]


# -- reading again, and reading a large category -----------------------------------


def test_a_category_that_disagrees_is_read_again_once_from_the_categories():
    business = shop(categories=2, items=25, fault=fake.SELL_ONE)
    assert checks(run(business))["2"].result == "passed"
    assert listing_pages(business) == [1, 1]
    assert category_pages(business, "CAT-1") == [1, 2, 3, 1, 2, 3]
    # The one sold is not picked.
    assert {"item": "SKU-00001"} not in business.asked(ITEM)


def test_one_that_disagrees_again_fails_and_is_not_read_a_third_time():
    business = shop(fault=fake.COUNT)
    assert checks(run(business))["2"].code == "count_mismatch"
    assert listing_pages(business) == [1, 1]
    assert category_pages(business, "CAT-1") == [1, 1]
    assert category_pages(business, "CAT-2") == [1]


def test_more_than_100_reads_the_first_the_middle_two_and_the_last_page():
    business = shop(categories=2, items=5, big=150)
    assert checks(run(business))["2"].result == "passed"
    assert category_pages(business, "CAT-1") == [1, 7, 8, 15]
    assert category_pages(business, "CAT-2") == [1]


def test_more_than_100_is_looked_at_for_duplicates_only():
    business = shop(categories=1, items=5, big=150)
    run(business)
    # 40 of the 150 are read, which is not a count that disagrees.
    assert len(category_pages(business, "CAT-1")) == 4
    assert checks(run(shop(categories=1, items=5, big=150)))["2"].result == "passed"


def test_both_levels_are_read():
    business = shop(categories=2, children=2, items=3)
    run(business)
    assert {sent["category"] for sent in business.asked(BROWSE) if "category" in sent} == {
        "CAT-1", "CAT-1-1", "CAT-1-2", "CAT-2", "CAT-2-1", "CAT-2-2"}


# -- calls -------------------------------------------------------------------------


def test_at_2000_calls_the_run_stops_and_what_still_had_to_ask_fails():
    business = shop(categories=2100, items=1)
    result = run(business)
    assert len(business.calls) == acceptance.MAX_CALLS
    found = checks(result)
    for number in ("2", "2b", "3", "4", "2a"):
        assert (found[number].result, found[number].code) == ("failed", "too_many_calls"), number
    # Said from what was read: the categories were all there.
    assert (found["5"].result, found["5"].params) == ("passed", {"count": 0, "of": 2100})
    assert found["9"].result == "passed"
    assert result.result == "failed"


def test_not_reached_at_the_first_call_asks_nothing_more():
    business = shop(unreached="not_sent")
    result = run(business)
    assert len(business.calls) == 1
    assert [check.as_dict() for check in result.checks] == [
        {"check": "2", "result": "failed", "code": "unreachable", "params": {"kind": "not_sent"}},
        *({"check": number, "result": "failed", "code": "not_reached", "params": {}}
          for number in ("2b", "3", "4", "5", "2a")),
        {"check": "9", "result": "unverified", "code": "not_reached", "params": {}},
    ]


def test_not_reached_later_fails_that_check_and_the_next_runs():
    result = run(shop(unreached="unsure", unreached_role=SEARCH))
    found = checks(result)
    for number in ("3", "4"):
        assert (found[number].result, found[number].code, found[number].params) == (
            "failed", "unreachable", {"kind": "unsure"})
    assert [check.check for check in result.checks if check.result != "passed"] == ["3", "4"]


def test_slow_is_only_told():
    result = run(shop(seconds={2: 3.5}))
    assert checks(result)["9"].as_dict() == {"check": "9", "result": "slow", "code": "slow",
                                             "params": {"seconds": 3.5}}
    assert result.result == "passed"


def test_three_seconds_is_not_slow():
    assert checks(run(shop(seconds={2: 3.0})))["9"].result == "passed"


# -- picking -----------------------------------------------------------------------


def test_the_same_shop_gives_the_same_30_one_from_each_category_first():
    first, second = shop(categories=5, items=10), shop(categories=5, items=10)
    run(first)
    run(second)
    picked = [sent["item"] for sent in first.asked(ITEM)]
    assert picked == [sent["item"] for sent in second.asked(ITEM)]
    assert len(picked) == 30
    assert picked[:10] == ["SKU-00001", "SKU-00011", "SKU-00021", "SKU-00031", "SKU-00041",
                           "SKU-00002", "SKU-00012", "SKU-00022", "SKU-00032", "SKU-00042"]


def test_a_product_in_a_category_and_its_next_level_is_picked_once():
    business = shop(categories=1, children=2, items=2)
    run(business)
    # CAT-1 lists all four, then CAT-1-1 has 1 and 2, CAT-1-2 has 3 and 4.
    assert [sent["item"] for sent in business.asked(ITEM)] == ["SKU-00001", "SKU-00002", "SKU-00003", "SKU-00004"]


def test_pick_takes_each_groups_first_not_taken_round_after_round():
    groups = [[{"ref": "a"}, {"ref": "b"}], [{"ref": "a"}, {"ref": "c"}], [{"ref": "d"}]]
    assert [entry["ref"] for entry in acceptance.pick(groups)] == ["a", "c", "d", "b"]
    assert [entry["ref"] for entry in acceptance.pick(groups, count=2)] == ["a", "c"]
    assert acceptance.pick([]) == []


def test_a_shop_with_nothing_in_stock_does_not_search():
    business = shop(items=0)
    result = run(business)
    found = checks(result)
    for number in ("2b", "3", "4", "5"):
        assert (found[number].result, found[number].code) == ("unverified", "no_stock"), number
    assert found["2"].result == found["2a"].result == "passed"
    assert business.asked(SEARCH) == [] and business.asked(ITEM) == []
    assert result.result == "unverified"


def test_all_picked_taken_off_on_the_way_is_not_verified():
    result = run(shop(categories=2, items=2, fault=fake.REMOVE_ALL))
    found = checks(result)
    for number in ("2b", "3"):
        assert (found[number].result, found[number].code) == ("unverified", "no_stock"), number
    assert [check.check for check in result.checks if check.result != "passed"] == ["2b", "3"]
    assert result.result == "unverified"


def test_all_picked_sold_out_on_the_way_is_not_verified():
    result = run(shop(fault=fake.SELL_ALL))
    found = checks(result)
    assert (found["3"].result, found["3"].code) == ("unverified", "no_stock")
    assert [check.check for check in result.checks if check.result != "passed"] == ["3"]


def test_a_category_answer_out_of_form_leaves_nothing_to_pick():
    business = shop(children=1)
    # A next level, which is never a suggestion.
    business.categories[1].name = {"en": " "}
    found = checks(run(business))
    assert (found["2"].result, found["2"].code, found["2"].params) == (
        "failed", "bad_answer", {"where": "answer.items[0].children[0].name.en"})
    for number in ("2b", "3", "5", "2a"):
        assert (found[number].result, found[number].code) == ("unverified", "incomplete"), number
    # Check 4 runs all the same.
    assert found["4"].result == "passed"


# -- searching by long names -------------------------------------------------------


@pytest.mark.parametrize("limit", [100, 40])
def test_a_long_name_is_cut_at_a_space_to_the_shorter_limit(limit):
    business = shop(long_names=True)
    assert checks(run(business, catalog_manifest(query_chars=limit)))["3"].result == "passed"
    names = {product.name["en"] for product in business.products}
    queries = [sent["query"] for sent in business.asked(SEARCH) if sent["query"] != acceptance.NOTHING]
    assert queries
    for query in queries:
        assert len(query) <= limit
        name = next(name for name in names if name.startswith(query))
        assert name[len(query)] == " "


# -- what the results hold ---------------------------------------------------------


PLACE = re.compile(r"answer(\.[a-z_]+|\[[0-9]+\])*")
PARAMS = {"where", "error", "kind", "count", "expected", "found", "of", "seconds", "categories"}


def test_results_hold_only_numbers_codes_and_places():
    shops = [shop(**options) for options, *_ in WRONG.values()]
    shops += [shop(**options) for options in PASSING.values()]
    shops += [shop(unreached="unsure"), shop(fault=fake.REMOVE_ALL), shop(items=0)]
    for business in shops:
        result = run(business)
        written = json.dumps(result.as_list(), ensure_ascii=False)
        for word in ("SKU", "CAT-", "Widget", "Aisle", "小部件", "Barang", "extra", "MYR", "12.90"):
            assert word not in written
        for check in result.checks:
            assert check.result in ("passed", "failed", "unverified", "slow")
            assert (check.code is None) == (check.result == "passed")
            assert check.code is None or check.code in acceptance.CODES
            assert set(check.params) <= PARAMS
            for key, value in check.params.items():
                if key == "where":
                    assert PLACE.fullmatch(value)
                elif key == "kind":
                    assert value in acceptance.UNREACHED
                elif key == "error":
                    assert value in (*acceptance.ERRORS, acceptance.OTHER)
                else:
                    assert isinstance(value, (int, float)) and not isinstance(value, bool)


def test_an_error_code_not_in_the_contract_is_other():
    business = shop()
    real = business.read

    def read(role, input, member=None):
        return acceptance.Reply(error="ODD_THING") if role == ITEM else real(role, input, member)

    business.read = read
    found = checks(run(business))
    assert (found["2b"].code, found["2b"].params) == ("error_answer", {"error": "other"})


def test_a_pack_not_known_is_refused_before_asking():
    business = shop()
    with pytest.raises(ValueError):
        acceptance.accept(catalog_manifest(), ["shipping"], business.read, business.preview)
    assert business.calls == []


# -- the orders and refunds packs --------------------------------------------------


def run_members(business, to_check=("orders", "refunds"), manifest=None, members="given") -> dict:
    """Each pack's result by name; `members` the shop's own unless given."""
    if members == "given":
        members = business.members()
    results = acceptance.accept(manifest or shop_manifest(), to_check, business.read, business.preview, members)
    return {result.pack: result for result in results}


def never_sent(business) -> None:
    """Nothing was sent; every preview was of a refund."""
    assert business.sent == []
    assert {role for role, _, _ in business.previews} <= {REFUNDS_REQUEST}


def test_a_shop_that_keeps_to_the_contract_passes_both_packs():
    business = shop()
    found = run_members(business)
    assert [check.check for check in found["orders"].checks] == list(acceptance.ORDERS_CHECKS)
    assert [check.check for check in found["refunds"].checks] == list(acceptance.REFUNDS_CHECKS)
    for pack in ("orders", "refunds"):
        assert [(check.check, check.result, check.code) for check in found[pack].checks
                if check.result != "passed"] == []
        assert found[pack].result == "passed"
    never_sent(business)
    # Check 6 by no one, check 8 by a.
    assert business.previews == [(REFUNDS_REQUEST, {"order": fake.ORDER_A}, None),
                                 (REFUNDS_REQUEST, {"order": fake.ORDER_A}, "a")]


def test_every_role_is_asked_by_no_one_and_the_rest_by_the_test_members():
    business = shop()
    run_members(business)
    by_no_one = {role for role, _, member in business.calls + business.previews if member is None}
    assert by_no_one == {ORDERS_LIST, ORDERS_STATUS, REFUNDS_STATUS, REFUNDS_REQUEST}
    assert {"refund": acceptance.NO_REFUND} in business.asked(REFUNDS_STATUS)
    # a asks for b's order and b's refund request; b for their own.
    assert (ORDERS_STATUS, {"order": fake.ORDER_B}, "a") in business.calls
    assert (REFUNDS_STATUS, {"refund": fake.REFUND_B}, "a") in business.calls
    assert (REFUNDS_STATUS, {"refund": fake.REFUND_B}, "b") in business.calls


def test_a_order_on_the_fifth_page_is_found_and_on_the_sixth_is_not():
    business = shop(extra_orders=45)
    assert run_members(business, ["orders"])["orders"].result == "passed"
    assert [sent["page"] for sent in business.asked(ORDERS_LIST) if sent] == [1, 1, 2, 3, 4, 5]
    found = checks(run_members(shop(extra_orders=50), ["orders"])["orders"])
    assert (found["7"].result, found["7"].code) == ("failed", "own_order_missing")


MEMBERS_WRONG = {
    "orders listed to no one": (fake.LIST_ANYONE, "orders", "6", "identity_not_asked", {}),
    "an order shown to no one": (fake.STATUS_ANYONE, "orders", "6", "identity_not_asked", {}),
    "a refund request empty to no one": (fake.REFUND_ANYONE, "refunds", "6", "identity_not_asked", {}),
    "a refund previewed by no one": (fake.PREVIEW_ANYONE, "refunds", "6", "identity_not_asked", {}),
    "b's order in a's list": (fake.LISTS_OTHERS, "orders", "7", "other_order_seen", {}),
    "b's order shown to a": (fake.SHOWS_OTHERS, "orders", "7", "other_order_seen", {}),
    "b's order not allowed to a": (fake.OTHERS_REFUSED, "orders", "7", "wrong_error",
                                   {"expected": "NOT_FOUND", "found": "NOT_ALLOWED"}),
    "a's order not listed": (fake.OWN_UNLISTED, "orders", "7", "own_order_missing", {}),
    "b's refund request shown to a": (fake.SHOWS_REFUND, "refunds", "7", "other_order_seen", {}),
    "a request no one has answered empty": (fake.NONE_EMPTY, "refunds", "7", "wrong_error",
                                            {"expected": "NOT_FOUND", "found": "empty"}),
    "a preview makes a request": (fake.PREVIEW_CREATES, "refunds", "8", "request_created", {}),
    "a preview with no summary": (fake.BAD_PREVIEW, "refunds", "8", "bad_answer", {"where": "answer.summary"}),
}


@pytest.mark.parametrize(("fault", "pack", "number", "code", "params"), MEMBERS_WRONG.values(),
                         ids=MEMBERS_WRONG.keys())
def test_a_shop_with_one_thing_wrong_fails_that_check_of_that_pack_only(fault, pack, number, code, params):
    business = shop(fault=fault)
    found = run_members(business)
    assert found[pack].result == "failed"
    check = checks(found[pack])[number]
    assert (check.result, check.code, check.params) == ("failed", code, params)
    assert code in acceptance.CODES
    assert [check.check for check in found[pack].checks if check.result != "passed"] == [number]
    other = found["refunds" if pack == "orders" else "orders"]
    assert other.result == "passed"
    never_sent(business)


def test_an_order_b_cannot_find_either_is_not_verified_in_both_packs():
    found = run_members(shop(fault=fake.B_HIDDEN))
    for pack in ("orders", "refunds"):
        check = checks(found[pack])["7"]
        assert (check.result, check.code) == ("unverified", "other_order_missing")
        assert [check.check for check in found[pack].checks if check.result != "passed"] == ["7"]
        assert found[pack].result == "unverified"


def test_a_preview_of_a_s_order_after_its_time_is_not_verified():
    business = shop(fault=fake.EXPIRED)
    result = run_members(business, ["refunds"])["refunds"]
    assert checks(result)["8"].as_dict() == {"check": "8", "result": "unverified", "code": "preview_refused",
                                             "params": {"error": "NOT_ALLOWED"}}
    assert result.result == "unverified"
    # a's order is read again after the preview all the same.
    assert business.asked(ORDERS_STATUS, order=fake.ORDER_A)[-2:] == [{"order": fake.ORDER_A}] * 2
    never_sent(business)


def test_no_test_members_is_not_verified_and_asks_nothing():
    for members in (None, acceptance.Members(), acceptance.Members(fake.MEMBER_A, fake.ORDER_A, fake.MEMBER_B, "")):
        business = shop()
        found = run_members(business, members=members)
        for pack, numbers in (("orders", ("6", "7")), ("refunds", ("6", "7", "8"))):
            for number in numbers:
                check = checks(found[pack])[number]
                assert (check.result, check.code) == ("unverified", "no_test_members"), (pack, number)
            # Not a pass.
            assert found[pack].result == "unverified"
        assert business.calls == [] and business.previews == []


def test_orders_pack_not_ready_leaves_refunds_7_and_8_unverified():
    business = shop()
    result = run_members(business, ["refunds"], manifest=shop_manifest(orders_ready=False))["refunds"]
    found = checks(result)
    assert found["6"].result == "passed"
    for number in ("7", "8"):
        assert (found[number].result, found[number].code) == ("unverified", "needs_orders"), number
    assert result.result == "unverified"
    assert business.asked(ORDERS_STATUS) == []


def test_b_with_no_refund_request_is_not_verified():
    result = run_members(shop(b_refund=False), ["refunds"])["refunds"]
    assert [(check.check, check.result, check.code) for check in result.checks if check.result != "passed"] == [
        ("7", "unverified", "needs_refund")]
    assert result.result == "unverified"


def test_the_ways_of_not_verifying_are_told_apart():
    runs = [
        run_members(shop(), ["refunds"], members=None),
        run_members(shop(fault=fake.EXPIRED), ["refunds"]),
        run_members(shop(), ["refunds"], manifest=shop_manifest(orders_ready=False)),
        run_members(shop(b_refund=False), ["refunds"]),
    ]
    codes = [tuple(check.code for check in found["refunds"].checks if check.result == "unverified")
             for found in runs]
    assert codes == [("no_test_members",) * 3, ("preview_refused",), ("needs_orders",) * 2, ("needs_refund",)]


def test_the_same_member_or_order_for_a_and_b_is_refused_before_asking():
    business = shop()
    for members in (acceptance.Members(fake.MEMBER_A, fake.ORDER_A, fake.MEMBER_A, fake.ORDER_B),
                    acceptance.Members(fake.MEMBER_A, fake.ORDER_A, fake.MEMBER_B, fake.ORDER_A)):
        with pytest.raises(ValueError) as refused:
            run_members(business, members=members)
        for word in (fake.MEMBER_A, fake.ORDER_A, fake.MEMBER_B, fake.ORDER_B):
            assert word not in str(refused.value)
    assert business.calls == [] and business.previews == []


def test_not_reached_at_the_first_call_asks_nothing_more_of_the_pack():
    business = shop(unreached="not_sent")
    found = run_members(business, ["orders"])
    assert [check.as_dict() for check in found["orders"].checks] == [
        {"check": "6", "result": "failed", "code": "unreachable", "params": {"kind": "not_sent"}},
        {"check": "7", "result": "failed", "code": "not_reached", "params": {}},
        {"check": "9", "result": "unverified", "code": "not_reached", "params": {}},
    ]
    assert len(business.calls) == 1


def test_at_2000_calls_the_orders_and_refunds_checks_still_to_ask_fail():
    business = shop(categories=2100, items=1)
    found = run_members(business, ["catalog", "orders", "refunds"])
    assert len(business.calls) + len(business.previews) == acceptance.MAX_CALLS
    for pack, numbers in (("orders", ("6", "7")), ("refunds", ("6", "7", "8"))):
        for number in numbers:
            check = checks(found[pack])[number]
            assert (check.result, check.code) == ("failed", "too_many_calls"), (pack, number)
        assert checks(found[pack])["9"].result == "passed"
    never_sent(business)


def test_a_slow_preview_is_told():
    business = shop()
    real = business.preview

    def preview(role, input, member=None):
        reply = real(role, input, member)
        return acceptance.Reply(data=reply.data, error=reply.error, seconds=4.0)

    business.preview = preview
    result = run_members(business, ["refunds"])["refunds"]
    assert checks(result)["9"].as_dict() == {"check": "9", "result": "slow", "code": "slow",
                                             "params": {"seconds": 4.0}}
    assert result.result == "passed"


SECRETS = (fake.MEMBER_A, fake.MEMBER_B, fake.ORDER_A, fake.ORDER_B, fake.REFUND_B, "MEM-", "SO-", "RF-",
           "25.80", "12.90", "MYR", "Widget", "SKU")


def test_no_member_order_or_amount_in_results_logs_or_errors(caplog):
    caplog.set_level(logging.DEBUG)
    written = []
    for options in [dict(), dict(fault=fake.B_HIDDEN), dict(b_refund=False), dict(extra_orders=50),
                    *(dict(fault=fault) for fault, *_ in MEMBERS_WRONG.values()), dict(fault=fake.EXPIRED)]:
        business = shop(**options)
        found = run_members(business)
        for result in found.values():
            written.append(json.dumps(result.as_list(), ensure_ascii=False))
            written.append(repr(result))
            for check in result.checks:
                assert check.code is None or check.code in acceptance.CODES
                assert set(check.params) <= {"where", "error", "kind", "expected", "found", "seconds"}
                for key, value in check.params.items():
                    if key == "where":
                        assert PLACE.fullmatch(value)
                    elif key in ("error", "expected"):
                        assert value in (*acceptance.ERRORS, acceptance.OTHER)
                    elif key == "found":
                        assert value in (*acceptance.ERRORS, acceptance.OTHER, acceptance.EMPTY,
                                         acceptance.ANSWERED)
        written.append(repr(business.members()))
    written.append(caplog.text)
    for text in written:
        for word in SECRETS:
            assert word not in text


# -- the enquiry, quotes and service packs (DESIGN_CONTACT_FORM.md 12.11, CHAT-TASK-240) ------

CONTACT_PACKS = ("enquiry", "quotes", "service")
FIVE = ("catalog", "orders", "refunds", "delivery", "ordering")
ROLE_OF = {"enquiry": fake.ENQUIRY, "quotes": fake.QUOTES, "service": fake.SERVICE}
ADDRESS_OF = {"none": "enquiry", "optional": "quotes", "required": "service"}


def run_contact(business, to_check=CONTACT_PACKS, tested=CONTACT_PACKS, manifest=None, **more) -> dict:
    """Each pack's result by name, the previews of `tested` said tested; the manifest of the shop's addresses."""
    results = acceptance.accept(
        manifest or fake.contact_manifest(business.addresses), to_check, business.read, business.preview,
        contact_preview=business.contact_preview, preview_tested=tested, **more,
    )
    return {result.pack: result for result in results}


def flags(business, role) -> list[tuple[bool, bool]]:
    return [(given, address) for asked, _input, given, address in business.contact_previews if asked == role]


def test_a_system_that_keeps_to_12_9_passes_each_contact_pack_asking_nothing_but_previews():
    business = shop()

    found = run_contact(business)

    assert list(found) == list(CONTACT_PACKS)
    for result in found.values():
        assert [check.check for check in result.checks] == list(acceptance.CONTACT_CHECKS)
        assert [(check.result, check.code) for check in result.checks] == [("passed", None)] * 4
        assert result.result == "passed"
    assert checks(found["service"])["9"].params == {"seconds": 0.01}
    # Nothing read, no refund previewed, nothing sent, and no test member asked for.
    assert (business.calls, business.previews, business.sent) == ([], [], [])


@pytest.mark.parametrize(("rule", "asked"), [
    ("none", [(True, False), (False, False)]),
    ("optional", [(True, False), (True, True), (False, False)]),
    ("required", [(True, True), (False, False), (True, False)]),
])
def test_each_address_rule_is_asked_as_many_times_and_as_12_11_says(rule, asked):
    business = shop(addresses={**fake.ADDRESSES, fake.QUOTES: rule})

    found = run_contact(business, ["quotes"], ["quotes"])

    assert found["quotes"].result == "passed"
    assert flags(business, fake.QUOTES) == asked


def test_every_contact_pack_is_asked_by_its_own_address_rule():
    business = shop()

    run_contact(business)

    for rule, pack in ADDRESS_OF.items():
        assert len(flags(business, ROLE_OF[pack])) == {"none": 2, "optional": 3, "required": 3}[rule]
    assert [role for role, *_ in business.contact_previews] == [fake.ENQUIRY] * 2 + [fake.QUOTES] * 3 + [
        fake.SERVICE] * 3


def test_the_input_is_only_topic_and_details_in_fixed_english_within_the_manifests_most():
    business = shop()

    run_contact(business, manifest=fake.contact_manifest(topic_chars=7))

    (_, topic), (_, details) = acceptance.CONTACT_INPUT
    assert {json.dumps(input, sort_keys=True) for _role, input, *_ in business.contact_previews} == {
        json.dumps({"topic": topic[:7], "details": details}, sort_keys=True)}
    assert topic.isascii() and details.isascii() and "test" in topic.lower() + details.lower()
    # No contact details, and none of the names the form keeps to itself.
    for _role, input, *_ in business.contact_previews:
        assert not set(input) & {"contact", "address", "phone", "email", "name"}


def test_an_enum_topic_is_given_its_first_choice():
    text = json.loads(fake.contact_manifest_text())
    quote = next(written for written in text["capabilities"] if written["name"] == "shop_quote")
    quote["input_schema"]["properties"]["topic"] = {"type": "string", "enum": ["roof", "leak"]}
    manifest = manifests.read_manifest(json.dumps(text).encode("utf-8"), "shop")
    assert isinstance(manifest, manifests.Manifest), manifest
    business = shop()

    assert run_contact(business, ["quotes"], ["quotes"], manifest=manifest)["quotes"].result == "passed"
    assert {input["topic"] for _role, input, *_ in business.contact_previews} == {"roof"}


CONTACT_WRONG = {
    "refused": (dict(fault=fake.CONTACT_REFUSED), CONTACT_PACKS, "16", "error_answer", {"error": "NOT_ALLOWED"}),
    "conflict": (dict(fault=fake.CONTACT_CONFLICT), CONTACT_PACKS, "16", "error_answer", {"error": "CONFLICT"}),
    "an address refused": (dict(fault=fake.ADDRESS_REFUSED), ("quotes", "service"), "16", "error_answer",
                           {"error": "INVALID_INPUT"}),
    "no summary": (dict(fault=fake.NO_SUMMARY), CONTACT_PACKS, "16", "bad_answer", {"where": "answer.summary"}),
    "no contact answered": (dict(fault=fake.CONTACT_IGNORED), CONTACT_PACKS, "17", "wrong_error",
                            {"expected": "INVALID_INPUT", "found": "ready"}),
    "no address answered": (dict(fault=fake.ADDRESS_IGNORED), ("service",), "17", "wrong_error",
                            {"expected": "INVALID_INPUT", "found": "ready"}),
    "another error": (dict(fault=fake.CONTACT_NOT_FOUND), CONTACT_PACKS, "17", "wrong_error",
                      {"expected": "INVALID_INPUT", "found": "NOT_FOUND"}),
}


@pytest.mark.parametrize(("options", "failing", "number", "code", "params"), CONTACT_WRONG.values(),
                         ids=CONTACT_WRONG.keys())
def test_a_contact_role_with_one_thing_wrong_fails_that_check_only(options, failing, number, code, params):
    found = run_contact(shop(**options))

    for pack, result in found.items():
        if pack not in failing:
            assert result.result == "passed", pack
            continue
        assert result.result == "failed", pack
        assert [(check.check, check.result, check.code, check.params) for check in result.checks
                if check.result != "passed"] == [(number, "failed", code, params)], pack
        assert code in acceptance.CODES


def _answering(business, answer):
    """The shop's contact previews, but `answer` for one with no contact details given."""
    def contact_preview(role, input, contact_given, address_given):
        business.contact_previews.append((role, dict(input), contact_given, address_given))
        if not contact_given:
            return answer
        return acceptance.Reply(data={"status": "ready", "summary": "Passed on."}, seconds=0.01)
    return contact_preview


@pytest.mark.parametrize(("answer", "found"), [
    (acceptance.Reply(data={"status": "ok", "data": {"ref": "E-1"}}), "ok"),
    (acceptance.Reply(data={"status": "ready", "summary": "Passed on."}), "ready"),
    (acceptance.Reply(data=None), "ready"),
    (acceptance.Reply(error="NOT_ALLOWED"), "NOT_ALLOWED"),
    (acceptance.Reply(error="SOMETHING_ELSE"), "other"),
])
def test_check_17_says_what_was_answered_instead_of_invalid_input(answer, found):
    business = shop()

    (result,) = acceptance.accept(fake.contact_manifest(), ["enquiry"], business.read, business.preview,
                                  contact_preview=_answering(business, answer), preview_tested=["enquiry"])

    assert checks(result)["17"].as_dict() == {"check": "17", "result": "failed", "code": "wrong_error",
                                              "params": {"expected": "INVALID_INPUT", "found": found}}
    assert checks(result)["16"].result == "passed"


def test_a_pack_not_said_tested_is_unverified_by_check_18_alone():
    business = shop()

    found = run_contact(business, tested=["service"])

    for pack in ("enquiry", "quotes"):
        assert found[pack].result == "unverified"
        assert checks(found[pack])["18"].as_dict() == {"check": "18", "result": "unverified",
                                                       "code": "preview_untested", "params": {}}
        assert [check.check for check in found[pack].checks if check.result != "passed"] == ["18"]
    assert found["service"].result == "passed"
    # Asked all the same: check 18 asks nothing.
    assert len(business.contact_previews) == 8


def test_a_failed_check_beside_one_not_said_tested_fails_the_pack():
    found = run_contact(shop(fault=fake.CONTACT_REFUSED), tested=())

    assert {result.result for result in found.values()} == {"failed"}


@pytest.mark.parametrize(("to_check", "tested"), [
    (["enquiry"], ["quotes"]),
    (["catalog", "enquiry"], ["catalog"]),
    (["enquiry"], ["booking"]),
])
def test_previews_said_tested_of_a_pack_not_checked_this_run_run_nothing(to_check, tested):
    business = shop()

    with pytest.raises(ValueError):
        run_contact(business, to_check, tested, manifest=fake.contact_manifest())

    assert (business.calls, business.previews, business.contact_previews) == ([], [], [])


def test_a_contact_pack_without_a_way_to_say_what_was_filled_in_runs_nothing():
    business = shop()

    with pytest.raises(ValueError):
        acceptance.accept(fake.contact_manifest(), ["catalog", "service"], business.read, business.preview)

    assert (business.calls, business.contact_previews) == ([], [])


def test_the_contact_packs_not_reached_at_the_first_call_ask_nothing_more():
    business = shop(unreached="not_sent")

    found = run_contact(business)

    for result in found.values():
        assert [(check.check, check.result, check.code) for check in result.checks] == [
            ("16", "failed", "unreachable"), ("17", "failed", "not_reached"), ("18", "failed", "not_reached"),
            ("9", "unverified", "not_reached")]
        assert checks(result)["16"].params == {"kind": "not_sent"}
    # One call each, and nothing after it.
    assert len(business.contact_previews) == 3


def test_a_slow_contact_preview_is_said_by_check_9():
    business = shop()
    real = business.contact_preview

    def slow(role, input, contact_given, address_given):
        reply = real(role, input, contact_given, address_given)
        return acceptance.Reply(data=reply.data, error=reply.error, seconds=4.0)

    business.contact_preview = slow
    found = run_contact(business, ["enquiry"], ["enquiry"])

    assert checks(found["enquiry"])["9"].as_dict() == {"check": "9", "result": "slow", "code": "slow",
                                                       "params": {"seconds": 4.0}}
    assert found["enquiry"].result == "passed"


def test_the_five_other_packs_results_are_as_before_beside_the_contact_packs():
    alone, together = shop(), shop()
    hosts = (fake.HOST,)

    before = acceptance.accept(fake.links_manifest(), FIVE, alone.read, alone.preview, alone.members(),
                               places=alone.places(), link_hosts=hosts, now=alone.clock, open_link=alone.open)
    after = acceptance.accept(fake.contact_manifest(), (*FIVE, *CONTACT_PACKS), together.read, together.preview,
                              together.members(), places=together.places(), link_hosts=hosts, now=together.clock,
                              open_link=together.open, contact_preview=together.contact_preview,
                              preview_tested=CONTACT_PACKS)

    assert [result.pack for result in after] == [*FIVE, *CONTACT_PACKS]
    assert [(result.pack, result.result, result.as_list()) for result in before] == [
        (result.pack, result.result, result.as_list()) for result in after[:5]]
    assert {result.result for result in after} == {"passed"}
    assert together.calls == alone.calls and together.previews == alone.previews
    assert together.sent == [] and alone.contact_previews == []


def test_the_contact_checks_results_hold_only_codes_and_fixed_words():
    for options in [dict(), *(options for options, *_ in CONTACT_WRONG.values()), dict(unreached="unsure")]:
        for result in run_contact(shop(**options), tested=["quotes"]).values():
            for check in result.checks:
                assert check.code is None or check.code in acceptance.CODES
                assert set(check.params) <= {"where", "error", "kind", "expected", "found", "seconds"}
                for key, value in check.params.items():
                    if key == "found":
                        assert value in (*acceptance.ERRORS, acceptance.OTHER, acceptance.OK, acceptance.READY)
            text = json.dumps(result.as_list()) + repr(result)
            assert "passed on to the shop" not in text and "Acceptance test" not in text
