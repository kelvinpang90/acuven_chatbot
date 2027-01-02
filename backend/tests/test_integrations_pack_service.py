"""The packs an integration should have, its restricted categories, its packs' status and what each code means
(CHAT-TASK-203), without a database.

DESIGN_CAPABILITY_PACKS.md 3.2, 13.5 and 13.6. The lists' checks, `status_of`
from stored values -- the manifest is test_integrations_packs.py's `READY`,
every pack ready -- and the Chinese and English explanations. Writing and
reading against a database is test_integrations_pack_service_db.py's.
"""
import copy
import re
from datetime import datetime

import pytest

from app.integrations import acceptance, capabilities, pack_service, packs
from app.integrations.pack_service import Issue
from app.tenancy import service
from tests.test_integrations_packs import READY, READY_1_4, READY_ALL, as_written, changed, of, read

BASE_URL = "https://shop.example.com"
TENANT_REF = "tenant-apple"
RAN_AT = datetime(2026, 12, 30, 9, 0, 0)
SHOP_HOST = "shop.example.com"
# The packs up to 1.3 (DESIGN_MORE_PACKS.md 12.4), before the contact packs.
PACKS_1_3 = ("catalog", "orders", "refunds", "delivery", "ordering")


def _definition(data, pack):
    return packs.definition(read(data), as_written(data), pack)


def _run(data=READY, pack="catalog", result="passed", checks=(), **overrides):
    """A run against `data` as it is, at this address and tenant_ref, unless `overrides` say otherwise."""
    values = dict(
        result=result, base_url=BASE_URL, tenant_ref=TENANT_REF, definition=_definition(data, pack),
        ran_by="operator-stone", ran_at=RAN_AT, checks=list(checks),
    )
    return pack_service.Ran(**{**values, **overrides})


def _status(data=READY, expected=("catalog", "orders", "refunds"), runs=None, opened=(), allowed=None,
            link_hosts=None):
    listed = (read(data), as_written(data)) if data is not None else None
    return pack_service.status_of(
        integration_id=7, public_id="ig_" + "a" * 24, kind="shop", base_url=BASE_URL, tenant_ref=TENANT_REF,
        expected=list(expected) if expected is not None else None, allowed=allowed, listed=listed,
        runs=runs or {}, opened=list(opened), link_hosts=link_hosts,
    )


def _packs(status):
    return {pack.pack: pack for pack in status.packs}


def _codes(issues):
    return [issue.code for issue in issues]


def _without(*names):
    def apply(data):
        data["capabilities"] = [written for written in data["capabilities"] if written["name"] not in names]
        data["packs"] = [pack for pack in data["packs"] if pack != "refunds" or "shop_refund" not in names]
    return apply


# --- the lists


def test_the_packs_are_taken_once_each_in_a_fixed_order():
    assert pack_service.check_packs(["refunds", "catalog", "refunds"]) == ["catalog", "refunds"]
    assert pack_service.check_packs(("orders",)) == ["orders"]
    assert pack_service.check_packs([]) == []


@pytest.mark.parametrize("packs_given", [["catalog", "loyalty"], ["booking"], ["Catalog"]])
def test_a_pack_not_known_is_refused(packs_given):
    with pytest.raises(service.Refused, match="not a pack known"):
        pack_service.check_packs(packs_given)


def test_the_delivery_and_ordering_packs_are_taken_in_the_designs_order():
    assert pack_service.check_packs(["ordering", "refunds", "delivery", "catalog", "ordering"]) == [
        "catalog", "refunds", "delivery", "ordering"]
    assert pack_service.check_packs(list(packs.PACKS)) == list(packs.PACKS)


def test_booking_is_still_only_named():
    with pytest.raises(service.Refused, match="only named so far: booking"):
        pack_service.check_packs(["delivery", "booking"])


def test_the_enquiry_quotes_and_service_packs_are_taken_in_the_designs_order():
    assert pack_service.check_packs(["service", "catalog", "enquiry", "quotes", "enquiry"]) == [
        "catalog", "enquiry", "quotes", "service"]


@pytest.mark.parametrize("given", ["catalog", None, {"catalog": True}, ["catalog", 1]])
def test_packs_not_a_list_of_names_are_refused(given):
    with pytest.raises(service.Refused, match="a list of names"):
        pack_service.check_packs(given)


def test_the_restricted_categories_are_taken_once_each_in_a_fixed_order():
    assert pack_service.check_restricted(["otc_medicine", "alcohol", "alcohol"]) == ["alcohol", "otc_medicine"]
    assert pack_service.check_restricted([]) == []


@pytest.mark.parametrize("forbidden", ["tobacco", "prescription"])
def test_tobacco_and_prescription_medicine_are_never_opened(forbidden):
    with pytest.raises(service.Refused, match="never sold in the chat"):
        pack_service.check_restricted(["alcohol", forbidden])


@pytest.mark.parametrize("unknown", ["weapons", "health", "Alcohol"])
def test_any_other_restricted_category_is_refused(unknown):
    with pytest.raises(service.Refused, match="only alcohol and otc_medicine may"):
        pack_service.check_restricted([unknown])


# --- the link hosts (DESIGN_MORE_PACKS.md 12.4)


def test_the_link_hosts_are_taken_once_each_in_alphabetical_order():
    given = ["shop.example.com", "pay.example.com.my", "shop.example.com", "xn--fiqs8s.example.com"]

    assert pack_service.check_link_hosts(given) == ["pay.example.com.my", "shop.example.com", "xn--fiqs8s.example.com"]
    assert pack_service.check_link_hosts(("a-1.b2.co",)) == ["a-1.b2.co"]


def test_five_hosts_are_taken_counted_without_repeats_and_six_refused():
    five = [f"shop{n}.example.com" for n in range(5)]

    assert pack_service.check_link_hosts([*five, *five]) == five
    with pytest.raises(service.Refused, match="at most 5 link hosts are registered; 6 were given"):
        pack_service.check_link_hosts([*five, "shop5.example.com"])


@pytest.mark.parametrize(
    ("host", "says"),
    [
        ("https://shop.example.com", "a web address"),
        ("shop.example.com/cart", "a web address"),
        ("shop.example.com:443", "a port"),
        ("203.0.113.7", "an IP address"),
        ("[2001:db8::1]", "an IP address"),
        ("*.example.com", "a wildcard"),
        ("localhost", "no dot"),
        ("Shop.Example.com", "not lowercase"),
        ("shop_one.example.com", "an underscore"),
        ("shop.example.com.", "ending in a dot"),
        ("商店.example.com", "xn-- form"),
        ("-shop.example.com", "each part is 1 to 63"),
        ("shop..example.com", "each part is 1 to 63"),
        ("a" * 64 + ".example.com", "each part is 1 to 63"),
        (".".join(["a" * 63] * 4) + ".com", "longer than 253"),
        ("shop.example.123", "last part has no letter"),
        ("", "no dot"),
    ],
)
def test_a_host_that_is_not_a_whole_lowercase_domain_name_is_refused_saying_which_it_is(host, says):
    with pytest.raises(service.Refused, match=re.escape(says)):
        pack_service.check_link_hosts(["shop.example.com", host])


@pytest.mark.parametrize("given", ["shop.example.com", None, ["shop.example.com", 7]])
def test_link_hosts_not_a_list_of_names_are_refused(given):
    with pytest.raises(service.Refused, match="a list of names"):
        pack_service.check_link_hosts(given)


@pytest.mark.parametrize(
    ("arguments", "says"),
    [({}, "give 1 to 5 link hosts, or clear them"), ({"hosts": []}, "give 1 to 5 link hosts, or clear them"),
     ({"hosts": ["shop.example.com"], "clear": True}, "not both"), ({"clear": "yes"}, "clear")],
    ids=["nothing", "an empty list", "both", "clear not a flag"],
)
def test_setting_link_hosts_needs_hosts_or_clear_never_both_nor_neither(arguments, says):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused, match=says):
        pack_service.set_link_hosts(None, actor="operator-stone", slug="acuven", kind="shop", **arguments)


# --- the status


def test_every_pack_ready_and_passed_has_nothing_to_tell():
    runs = {pack: _run(READY_1_4, pack=pack) for pack in packs.PACKS}
    status = _status(READY_1_4, expected=packs.PACKS, runs=runs,
                     opened=[("shop_browse", "catalog.browse"), ("shop_order", None)], link_hosts=[SHOP_HOST])

    assert (status.expected_packs, status.manifest_read, status.issues) == (packs.PACKS, True, ())
    found = _packs(status)
    assert list(found) == list(packs.PACKS)
    for pack in found.values():
        assert (pack.expected, pack.in_manifest, pack.ready, pack.result, pack.ran_at) == (
            True, True, True, "passed", RAN_AT
        )
        assert (pack.void, pack.counts, pack.issues) == (None, True, ())
    # By the role it was opened with, or the manifest's when it has none recorded.
    assert (found["catalog"].open, found["orders"].open, found["refunds"].open) == (
        ("shop_browse",), ("shop_order",), ()
    )


def test_the_delivery_and_ordering_packs_are_shown_ready_and_not_run_in_the_designs_order():
    # The ordering pack's own two needs met (DESIGN_MORE_PACKS.md 12.4), so that only its run is said.
    status = _status(READY_ALL, expected=PACKS_1_3, runs={"catalog": _run(READY_ALL)}, link_hosts=[SHOP_HOST])

    found = _packs(status)
    assert list(found) == ["catalog", "orders", "refunds", "delivery", "ordering"]
    for pack in ("delivery", "ordering"):
        assert (found[pack].expected, found[pack].in_manifest, found[pack].ready, found[pack].void) == (
            True, True, True, packs.NOT_RUN)
        assert found[pack].issues == (Issue(packs.NOT_RUN, {"pack": pack}),)


def test_the_delivery_and_ordering_packs_missing_are_said():
    found = _packs(_status(expected=packs.PACKS))

    assert list(found) == list(packs.PACKS)
    for pack in ("delivery", "ordering"):
        assert (found[pack].in_manifest, found[pack].ready) == (False, False)
        assert found[pack].issues[0] == Issue(pack_service.PACK_MISSING, {"pack": pack})


@pytest.mark.parametrize(
    ("runs", "link_hosts", "needs"),
    [
        ({}, None, [capabilities.NEEDS_CATALOG, capabilities.NEEDS_LINK_HOSTS]),
        ({"catalog": "passed"}, None, [capabilities.NEEDS_LINK_HOSTS]),
        ({"catalog": "failed"}, [SHOP_HOST], [capabilities.NEEDS_CATALOG]),
        ({"catalog": "unverified"}, [SHOP_HOST], [capabilities.NEEDS_CATALOG]),
        ({"catalog": "another address"}, [SHOP_HOST], [capabilities.NEEDS_CATALOG]),
        ({"catalog": "passed"}, [], [capabilities.NEEDS_LINK_HOSTS]),
        ({"catalog": "passed"}, [SHOP_HOST], []),
    ],
    ids=["neither", "no hosts", "catalog failed", "catalog unverified", "catalog run void", "hosts empty", "both"],
)
def test_the_ordering_pack_says_what_it_needs_before_its_run(runs, link_hosts, needs):
    made = {
        pack: _run(READY_ALL, pack=pack, base_url="https://old.example.com") if said == "another address"
        else _run(READY_ALL, pack=pack, result=said)
        for pack, said in runs.items()
    }
    made["ordering"] = _run(READY_ALL, pack="ordering", result="failed")

    status = _status(READY_ALL, expected=packs.PACKS, runs=made, link_hosts=link_hosts)

    ordering = _packs(status)["ordering"]
    assert ordering.issues == (
        *(Issue(need, {"pack": "ordering"}) for need in needs), Issue(packs.ACCEPTANCE_FAILED, {"pack": "ordering"}),
    )
    assert status.link_hosts == (tuple(link_hosts) if link_hosts else None)
    # Nothing of the others moves with them.
    for pack in ("catalog", "orders", "refunds", "delivery"):
        assert not {issue.code for issue in _packs(status)[pack].issues} & set(capabilities.ORDERING_NEEDS)


def test_the_catalog_pack_not_ready_is_what_the_ordering_pack_needs():
    data = copy.deepcopy(READY_ALL)
    data["capabilities"] = [written for written in data["capabilities"] if written["name"] != "shop_item"]

    found = _packs(_status(data, expected=packs.PACKS, runs={"catalog": _run(READY_ALL)}, link_hosts=[SHOP_HOST]))

    assert found["catalog"].ready is False
    assert _codes(found["ordering"].issues) == [capabilities.NEEDS_CATALOG, packs.NOT_RUN]


def test_the_ordering_pack_missing_from_the_manifest_says_nothing_it_needs():
    ordering = _packs(_status(expected=packs.PACKS))["ordering"]

    assert _codes(ordering.issues) == [pack_service.PACK_MISSING, packs.NOT_RUN]


def test_the_first_three_packs_are_said_as_before_with_or_without_link_hosts():
    runs = {"catalog": _run(result="failed"), "orders": _run(pack="orders")}

    assert _status(runs=runs).packs == _status(runs=runs, link_hosts=[SHOP_HOST]).packs


def test_a_pack_that_should_be_there_and_is_not_is_missing_as_long_as_it_is_not():
    data = changed(_without("shop_refund", "shop_refund_status"))
    runs = {"refunds": _run(pack="refunds")}

    refunds = _packs(_status(data, runs=runs))["refunds"]

    assert (refunds.expected, refunds.in_manifest, refunds.ready) == (True, False, False)
    assert refunds.issues[0] == Issue(pack_service.PACK_MISSING, {"pack": "refunds"})
    # A run before it went is no reason not to say so.
    assert pack_service.PACK_MISSING in _codes(refunds.issues)


def test_a_pack_the_manifest_has_and_should_not_is_listed_too():
    status = _status(expected=("catalog",))

    found = _packs(status)
    assert list(found) == ["catalog", "orders", "refunds"]
    assert (found["orders"].expected, found["orders"].in_manifest) == (False, True)
    assert found["orders"].issues[0] == Issue(pack_service.PACK_UNEXPECTED, {"pack": "orders"})
    assert pack_service.PACK_UNEXPECTED not in _codes(found["catalog"].issues)


def test_a_pack_not_ready_lists_every_problem():
    data = changed(_without("shop_item"))
    of("shop_browse")({"risk": "write_low", "requires_customer": True})(data)

    catalog = _packs(_status(data))["catalog"]

    assert catalog.ready is False
    problems = [issue for issue in catalog.issues if issue.code in pack_service.PROBLEM_CODES]
    assert problems == [
        Issue("wrong_level", {"role": "catalog.browse", "capability": "shop_browse"}),
        Issue("wrong_customer", {"role": "catalog.browse", "capability": "shop_browse"}),
        Issue("role_missing", {"role": "catalog.item"}),
    ]


@pytest.mark.parametrize(
    ("run", "void", "said"),
    [
        (None, packs.NOT_RUN, packs.NOT_RUN),
        (_run(base_url="https://old.example.com"), packs.ADDRESS_CHANGED, packs.ADDRESS_CHANGED),
        (_run(tenant_ref="tenant-pear"), packs.TENANT_REF_CHANGED, packs.TENANT_REF_CHANGED),
        (_run(definition="ab" * 32), packs.DEFINITION_CHANGED, packs.DEFINITION_CHANGED),
        (_run(result="failed"), None, packs.ACCEPTANCE_FAILED),
        (_run(result="unverified"), None, packs.ACCEPTANCE_UNVERIFIED),
    ],
)
def test_why_a_run_does_not_count_and_a_result_that_did_not_pass_are_told_apart(run, void, said):
    catalog = _packs(_status(runs={"catalog": run} if run else {}))["catalog"]

    assert (catalog.void, catalog.counts) == (void, void is None)
    assert _codes(catalog.issues) == [said]
    assert catalog.issues[0].params == {"pack": "catalog"}


def test_a_pack_not_ready_is_not_compared_by_its_definition():
    data = changed(_without("shop_item"))

    catalog = _packs(_status(data, runs={"catalog": _run(definition="ab" * 32)}))["catalog"]

    assert (catalog.void, catalog.result) == (None, "passed")


def test_packs_never_written_are_said_apart_from_none_wanted():
    never = _status(expected=None)
    none = _status(expected=())

    assert (never.expected_packs, _codes(never.issues)) == (None, [pack_service.EXPECTED_UNSET])
    assert all(pack.expected is None for pack in never.packs)
    assert not any(pack_service.PACK_UNEXPECTED in _codes(pack.issues) for pack in never.packs)
    assert (none.expected_packs, none.issues) == ((), ())
    assert all(pack_service.PACK_UNEXPECTED in _codes(pack.issues) for pack in none.packs)


def test_a_manifest_that_cannot_be_read_is_said_and_the_last_runs_given():
    runs = {"orders": _run(result="failed", definition="ab" * 32)}

    status = _status(None, expected=("catalog",), runs=runs)

    assert (status.manifest_read, _codes(status.issues)) == (False, [pack_service.NO_MANIFEST])
    found = _packs(status)
    assert list(found) == ["catalog", "orders"]
    assert (found["catalog"].expected, found["catalog"].result) == (True, None)
    assert (found["orders"].expected, found["orders"].result, found["orders"].ran_at) == (False, "failed", RAN_AT)
    for pack in found.values():
        assert (pack.in_manifest, pack.ready, pack.void, pack.counts) == (None, None, pack_service.UNKNOWN, None)
        assert _codes(pack.issues) == [pack_service.VALIDITY_UNKNOWN]


def test_the_places_taken_as_not_written_are_listed():
    data = changed(of("shop_browse")({"role": 5}))

    status = _status(data)

    assert status.issues == (Issue(pack_service.IGNORED, {"where": "capabilities[1].role"}),)


def test_a_runs_coded_checks_are_listed_and_anything_else_skipped():
    checks = [
        {"check": "2", "result": "passed"},
        {"check": "3", "result": "failed", "code": "search_missed", "params": {"count": 2, "of": 30}},
        {"check": "9", "result": "slow", "code": "slow", "params": {"seconds": 4.25, "nested": {"a": 1}}},
        {"check": "4", "result": "failed", "code": "made_up"},
        "not a check",
    ]

    catalog = _packs(_status(runs={"catalog": _run(result="failed", checks=checks)}))["catalog"]

    assert catalog.issues == (
        Issue(packs.ACCEPTANCE_FAILED, {"pack": "catalog"}),
        Issue("search_missed", {"check": "3", "count": 2, "of": 30}),
        Issue("slow", {"check": "9", "seconds": 4.25}),
    )


def test_the_restricted_categories_opened_are_given_as_stored():
    assert _status(allowed=["otc_medicine", "alcohol"]).allowed_restricted == ("alcohol", "otc_medicine")
    assert _status(allowed=[]).allowed_restricted == ()
    assert _status(allowed=None).allowed_restricted is None


# --- what each code means

# DESIGN_CAPABILITY_PACKS.md 13.6's table, as written there.
TABLE_13_6 = {
    "bad_answer": ("where",), "error_answer": ("error",), "unreachable": ("kind",), "not_reached": (),
    "too_many_calls": (), "duplicates": ("count",), "count_mismatch": ("expected", "found"),
    "forbidden_goods": ("count",), "incomplete": (), "item_wrong": ("count", "of"),
    "search_missed": ("count", "of"), "no_suggestions": (), "uncategorised": ("count", "of"), "no_stock": (),
    "no_test_members": (), "identity_not_asked": (), "own_order_missing": (), "other_order_missing": (),
    "other_order_seen": (), "wrong_error": ("expected", "found"), "needs_orders": (), "needs_refund": (),
    "preview_refused": ("error",), "request_created": (), "slow": ("seconds",),
}
# DESIGN_MORE_PACKS.md 12.5's table, as written there, and check 11's result `not_applicable` as its own code.
TABLE_12_5 = {
    "no_places": (), "not_served": (), "served": (), "needs_catalog": (), "no_link": ("count", "of"),
    "link_host": ("count", "of"), "link_not_opened": ("count", "of"), "link_expiry": ("count", "of"),
    "link_given": (), "not_applicable": (),
}
# DESIGN_CONTACT_FORM.md 12.11's only new code (CHAT-TASK-240); checks 16 and 17 give those of 13.6.
TABLE_12_11 = {"preview_untested": ()}
ALL_CODES = sorted({
    *TABLE_13_6, *TABLE_12_5, *TABLE_12_11, *packs.UNOPENABLE, *capabilities.UNOPENABLE, *pack_service.STATUS_CODES,
    packs.ROLE_MISSING, packs.ROLE_TWICE, packs.WRONG_LEVEL, packs.WRONG_CUSTOMER, packs.INPUT_MISSING,
    packs.INPUT_EXTRA, "contact_missing", "contact_in_input",
})
# What the other side, or a check, could have put in a parameter: none of it may be in a sentence.
HOSTILE = {
    "role": "shop_secret_role", "pack": "evil\x1b[31m", "capability": "shop_launch_codes",
    "where": "items[3].name", "error": "NOT_FOUND", "kind": "signature_refused", "count": "DROP TABLE",
    "of": True, "expected": "NOT_ALLOWED", "found": "empty", "seconds": float("nan"),
}
# Words a shop owner should not meet.
TECHNICAL = re.compile(r"_|\b(role|schema|manifest|json|api|pack|tenant|ref)\b", re.IGNORECASE)


def test_the_acceptance_codes_are_those_of_13_6_12_5_and_12_11_with_their_parameters():
    assert pack_service.ACCEPTANCE_PARAMS == {**TABLE_13_6, **TABLE_12_5, **TABLE_12_11}
    # Every code an acceptance run can give, and no other.
    assert sorted(pack_service.ACCEPTANCE_PARAMS) == sorted(acceptance.CODES)


def test_every_code_has_a_chinese_and_an_english_explanation():
    assert sorted(pack_service.EXPLANATIONS) == sorted(pack_service.CODES) == ALL_CODES
    assert len(pack_service.CODES) == len(set(pack_service.CODES))
    for code in ALL_CODES:
        zh, en = pack_service.EXPLANATIONS[code]
        assert zh.strip() and en.strip(), code


@pytest.mark.parametrize("code", sorted(TABLE_12_5))
def test_each_code_and_result_of_the_delivery_and_ordering_checks_is_explained_in_both_languages(code):
    zh, en = pack_service.EXPLANATIONS[code]
    assert zh.strip() and en.strip()
    explained = pack_service.explain(Issue(code, {"check": "13", "count": 2, "of": 3}))
    if "count" in TABLE_12_5[code]:
        assert ("2" in explained.zh and "3" in explained.zh) and ("2" in explained.en and "3" in explained.en)
    for text in (explained.zh, explained.en):
        for word in ("https", "example", "MY-", "SKU", "13"):
            assert word not in text


def test_check_18s_code_is_explained_in_both_languages_and_a_stored_one_listed():
    """DESIGN_CONTACT_FORM.md 12.11 (CHAT-TASK-240): the one code more, with both explanations."""
    assert acceptance.PREVIEW_UNTESTED == "preview_untested" and "preview_untested" in acceptance.CODES
    zh, en = pack_service.EXPLANATIONS["preview_untested"]
    assert zh.strip() and en.strip()
    explained = pack_service.explain(Issue("preview_untested", {"check": "18"}))
    assert "测试" in explained.zh and "请做接口的人" in explained.zh and "18" not in explained.zh
    assert "test" in explained.en and "18" not in explained.en
    checks = [{"check": "18", "result": "unverified", "code": "preview_untested", "params": {}}]
    assert pack_service._checks(checks) == [Issue("preview_untested", {"check": "18"})]


def test_the_five_other_packs_explanations_are_as_before():
    # A sample of each kind, word for word: the contact packs' work added none to them.
    assert pack_service.EXPLANATIONS["preview_refused"] == (
        "测试会员甲的订单现在不能申请退款，例如过了期限或已经申请过，这一条没法检查。请换一张还能退的订单。",
        "The first test member's order cannot be refunded now, for example it is too late or already asked for, so "
        "this could not be checked. Please give an order that can still be refunded.",
    )
    assert pack_service.EXPLANATIONS["not_applicable"] == (
        "说过所有地方都送，所以不用检查送不到的地方。如果不是这样，请联系我们改。",
        "You said you deliver everywhere, so no place you do not deliver to was checked. If that is not so, ask "
        "us to change it.",
    )
    assert pack_service.explain(Issue("wrong_error")).zh.startswith("系统说明出错的方式与约定的不同")


def test_a_stored_not_applicable_is_listed_with_its_explanation():
    checks = [{"check": "11", "result": "not_applicable", "code": "not_applicable", "params": {}},
              {"check": "13", "result": "failed", "code": "link_expiry", "params": {"count": 1, "of": 3}}]
    assert pack_service._checks(checks) == [Issue("not_applicable", {"check": "11"}),
                                            Issue("link_expiry", {"check": "13", "count": 1, "of": 3})]
    assert "所有地方都送" in pack_service.explain(Issue("not_applicable")).zh


@pytest.mark.parametrize("code", ALL_CODES)
@pytest.mark.parametrize("params", [{}, HOSTILE], ids=["none", "hostile"])
def test_an_explanation_has_nothing_the_other_side_wrote_nor_a_technical_word(code, params):
    explained = pack_service.explain(Issue(code, params))

    for text in (explained.zh, explained.en):
        assert "{" not in text and "}" not in text
        for value in HOSTILE.values():
            if isinstance(value, str):
                assert value not in text
    assert not re.search(r"[A-Za-z]", explained.zh), explained.zh
    assert not TECHNICAL.search(explained.en), explained.en


def test_an_explanation_gives_the_numbers_and_the_plain_names():
    assert "8" in pack_service.explain(Issue("count_mismatch", {"expected": 8, "found": 7})).zh
    assert "7" in pack_service.explain(Issue("count_mismatch", {"expected": 8, "found": 7})).en
    assert "4.2" in pack_service.explain(Issue("slow", {"seconds": 4.25})).en
    missing = pack_service.explain(Issue(packs.ROLE_MISSING, {"role": "catalog.item"}))
    assert "看一款商品的规格、价钱与库存" in missing.zh
    assert "showing one product's options, price and stock" in missing.en
    assert "订单查询" in pack_service.explain(Issue(pack_service.PACK_MISSING, {"pack": "orders"})).zh


def test_the_delivery_and_ordering_packs_and_roles_have_their_plain_names():
    delivery = pack_service.explain(Issue(pack_service.PACK_MISSING, {"pack": "delivery"}))
    ordering = pack_service.explain(Issue(packs.NOT_RUN, {"pack": "ordering"}))
    assert ("「运费与送达」" in delivery.zh, "delivery charge functions" in delivery.en) == (True, True)
    assert ("「下单链接」" in ordering.zh, "order link functions" in ordering.en) == (True, True)
    quote = pack_service.explain(Issue(packs.INPUT_MISSING, {"role": "delivery.quote"}))
    link = pack_service.explain(Issue(packs.ROLE_MISSING, {"role": "ordering.link"}))
    assert "查送到某地的运费与几天到" in quote.zh and "what delivery to a place costs" in quote.en
    assert "给商品与数量，拿回付款的链接" in link.zh and "a link to pay for the products" in link.en
    for explained in (delivery, ordering, quote, link):
        assert not re.search(r"[A-Za-z]", explained.zh), explained.zh
        assert not TECHNICAL.search(explained.en), explained.en


def test_the_contact_packs_and_roles_have_their_plain_names():
    names = {"enquiry": ("「客户登记」", "customer enquiry functions"),
             "quotes": ("「报价要求」", "quote request functions"),
             "service": ("「报修」", "repair and complaint functions")}
    for pack, (zh, en) in names.items():
        explained = pack_service.explain(Issue(pack_service.PACK_MISSING, {"pack": pack}))
        assert (zh in explained.zh, en in explained.en) == (True, True), pack
    roles = {"enquiry.submit": ("把顾客的需求交给店家跟进", "a customer's enquiry on to the shop"),
             "quotes.request": ("提交顾客的报价要求", "a customer's request for a quote"),
             "service.report": ("提交顾客的报修或投诉", "a customer's repair request or complaint")}
    for role, (zh, en) in roles.items():
        explained = pack_service.explain(Issue(packs.ROLE_MISSING, {"role": role}))
        assert (zh in explained.zh, en in explained.en) == (True, True), role
        assert not re.search(r"[A-Za-z]", explained.zh), explained.zh
        assert not TECHNICAL.search(explained.en), explained.en


@pytest.mark.parametrize("code", ["contact_missing", "contact_in_input"])
def test_the_contact_roles_two_problems_are_codes_explained_in_both_languages(code):
    assert code in pack_service.PROBLEM_CODES and code in pack_service.CODES
    assert pack_service.PROBLEM_CODES[-2:] == ("contact_missing", "contact_in_input")
    zh, en = pack_service.EXPLANATIONS[code]
    assert zh.strip() and en.strip()
    explained = pack_service.explain(Issue(code, {"role": "service.report", "capability": "shop_repair"}))
    assert "提交顾客的报修或投诉" in explained.zh and "repair request or complaint" in explained.en
    assert "shop_repair" not in explained.zh + explained.en
    assert "请做接口的人" in explained.zh


def test_a_contact_packs_problems_are_in_its_status():
    data = copy.deepcopy(READY_1_4)
    quote = next(written for written in data["capabilities"] if written["name"] == "shop_quote")
    quote["contact"] = {"address": "sometimes"}
    quote["input_schema"]["properties"]["phone"] = {"type": "string", "maxLength": 20}

    quotes = _packs(_status(data, expected=packs.PACKS))["quotes"]

    assert (quotes.in_manifest, quotes.ready) == (True, False)
    assert [issue for issue in quotes.issues if issue.code in pack_service.PROBLEM_CODES] == [
        Issue("contact_missing", {"role": "quotes.request", "capability": "shop_quote"}),
        Issue("contact_in_input", {"role": "quotes.request", "capability": "shop_quote"}),
    ]


def test_the_ordering_packs_two_reasons_are_explained_in_both_languages():
    """DESIGN_MORE_PACKS.md 12.4: each is a code of the module, with both explanations."""
    for code in capabilities.ORDERING_NEEDS:
        assert code in pack_service.CODES
        zh, en = pack_service.EXPLANATIONS[code]
        assert zh.strip() and en.strip(), code
    catalog = pack_service.explain(Issue(capabilities.NEEDS_CATALOG, {"pack": "ordering"}))
    hosts = pack_service.explain(Issue(capabilities.NEEDS_LINK_HOSTS, {"pack": "ordering"}))
    assert "「下单链接」" in catalog.zh and "「商品」" in catalog.zh and "product functions" in catalog.en
    assert "「下单链接」" in hosts.zh and "域名" in hosts.zh and "order link functions" in hosts.en


def test_every_role_and_pack_has_a_plain_name_in_both_languages():
    for language in (pack_service.ZH, pack_service.EN):
        assert set(pack_service.ROLE_NAMES[language]) == set(packs.ROLES)
        assert set(pack_service.PACK_NAMES[language]) == set(packs.PACKS)


def test_every_explanation_says_who_is_to_put_it_right_or_that_it_only_informs():
    who = (
        "请做接口的人", "请把这个位置告诉做接口的人", "请联系我们", "请店家", "请准备", "请确认", "请换", "请在系统里",
        "请照", "请先", "要我们",
    )
    for code in ALL_CODES:
        if code == pack_service.VALIDITY_UNKNOWN:
            # Only says what cannot be known yet; NO_MANIFEST beside it says who is to look.
            continue
        zh = pack_service.explain(Issue(code)).zh
        assert any(words in zh for words in who), code
