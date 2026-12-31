"""The acceptance run's rules for the catalog pack (CHAT-TASK-204).

DESIGN_CAPABILITY_PACKS.md 6.1 and 13.6, against tests.fake_business_system:
shops that keep to the contract pass every check; a shop that gets one thing
wrong fails that check only.
"""
import json
import re

import pytest

from app.integrations import acceptance
from tests import fake_business_system as fake
from tests.fake_business_system import BROWSE, ITEM, SEARCH, catalog_manifest, shop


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


def test_only_the_catalog_pack_is_checked_so_far():
    business = shop()
    with pytest.raises(ValueError):
        acceptance.accept(catalog_manifest(), ["orders"], business.read, business.preview)
    with pytest.raises(ValueError):
        acceptance.accept(catalog_manifest(), ["shipping"], business.read, business.preview)
    assert business.calls == []
