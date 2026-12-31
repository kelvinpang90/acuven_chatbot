"""The share of a pack's answer the console and the history keep (CHAT-TASK-202).

DESIGN_CAPABILITY_PACKS.md 4.1 and SUPPORT_CONTRACT_V1.md 12.4. Every answer here
is first passed through `answers.check_answer`, as the caller will; the counts of
what `answers.withhold_restricted` took out stay after trimming (CHAT-TASK-200).
"""
import copy

from app.integrations import answers, trim


def money(amount="12.90"):
    return {"amount": amount, "currency": "MYR"}


def name(length=20):
    return {"en": "E" * length, "zh": "中" * length, "ms": "M" * length}


def category(ref="15", length=20, children=0):
    data = {"ref": ref, "name": name(length), "available_items": 8}
    if children is not None:
        data["children"] = [category(f"{ref}-{index}", length, None) for index in range(children)]
    return data


def product(ref="301", length=20):
    return {"ref": ref, "name": name(length), "price": money(), "tax": "included", "stock": "in",
            "quantity": 40, "restricted": None, "offer": "Buy 2 save RM 3"}


def products(count=10, total=None, page=1, length=20, suggestions=0):
    total = count if total is None else total
    return {"kind": "products", "total": total, "page": page, "pages": max(1, -(-total // 10)),
            "items": [product(str(300 + index), length) for index in range(count)],
            "suggestions": [category(str(50 + index), length, None) for index in range(suggestions)]}


def categories(count=5, length=20, children=1):
    return {"kind": "categories", "uncategorised": 0, "total": count, "page": 1, "pages": 1,
            "items": [category(str(10 + index), length, children) for index in range(count)]}


def variant(ref, length=20):
    return {"ref": ref, "name": name(length), "price": money(), "stock": "low", "quantity": 3}


def item(variants=1, length=20, description="Whitening toothpaste."):
    return {**product(length=length), "description": description,
            "variants": [variant(f"301-{index}", length) for index in range(variants)]}


def order(ref="SO-1024"):
    return {"ref": ref, "ordered_on": "2026-12-28", "status": "shipped", "total": money("25.80")}


def order_line(ref, length=20):
    return {"ref": ref, "item": "301", "name": name(length), "quantity": 2, "amount": money("25.80")}


def order_detail(lines=1, length=20):
    return {**order(), "lines": [order_line(f"L{index}", length) for index in range(lines)],
            "refunded": money("0.00"), "refunds": [], "shipped_on": "2026-12-29", "carrier": None,
            "tracking": None, "delivered_on": None}


def checked(role, data, inputs=None):
    result = answers.check_answer(role, data, inputs)
    assert result.ok, result.problem
    return result.data


def kept(role, data):
    before = copy.deepcopy(data)
    result = trim.trim_answer(role, data)
    assert data == before
    assert len(trim.as_text(result)) <= trim.MAX_KEPT_CHARS
    return result


def refs(entries):
    return [entry["ref"] for entry in entries]


# -- an answer that fits ---------------------------------------------------------------


def test_an_answer_that_fits_is_kept_as_it_came():
    for role, data in ((answers.CATALOG_SEARCH, products(5)),
                       (answers.CATALOG_BROWSE, categories(5)),
                       (answers.CATALOG_ITEM, item(3)),
                       (answers.ORDERS_STATUS, order_detail(3)),
                       (answers.ORDERS_LIST, {"total": 2, "page": 1, "pages": 1, "items": [order("A"), order("B")]})):
        data = checked(role, data)
        assert len(trim.as_text(data)) <= trim.MAX_KEPT_CHARS
        assert kept(role, data) == data


def test_none_stays_none():
    assert trim.trim_answer(answers.ORDERS_STATUS, None) is None


def test_the_kept_copy_is_not_the_answer_itself():
    data = checked(answers.CATALOG_SEARCH, products(1))
    result = trim.trim_answer(answers.CATALOG_SEARCH, data)
    result["items"].clear()
    assert len(data["items"]) == 1


# -- a page ----------------------------------------------------------------------------


def test_a_long_page_loses_whole_entries_from_the_end_and_says_how_many():
    data = checked(answers.CATALOG_SEARCH, products(10, length=60))
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.CATALOG_SEARCH, data)
    count = len(result["items"])
    assert 0 < count < 10
    assert result["items"] == data["items"][:count]
    assert result["items_not_kept"] == 10 - count
    assert (result["total"], result["page"], result["pages"]) == (10, 1, 1)


def test_as_few_as_possible_are_dropped():
    data = checked(answers.CATALOG_SEARCH, products(10, length=60))
    result = kept(answers.CATALOG_SEARCH, data)
    one_more = copy.deepcopy(result)
    one_more["items"] = data["items"][:len(result["items"]) + 1]
    one_more["items_not_kept"] -= 1
    assert len(trim.as_text(one_more)) > trim.MAX_KEPT_CHARS


def test_page_two_keeps_its_place():
    data = checked(answers.CATALOG_BROWSE, products(10, total=30, page=2, length=60), {"category": "15"})
    result = kept(answers.CATALOG_BROWSE, data)
    assert result["items"][0] == data["items"][0]
    assert (result["total"], result["page"], result["pages"]) == (30, 2, 3)
    assert len(result["items"]) + result["items_not_kept"] == 10


def test_an_entry_is_never_cut_in_the_middle():
    data = checked(answers.CATALOG_SEARCH, products(10, length=60))
    result = kept(answers.CATALOG_SEARCH, data)
    for entry in result["items"]:
        assert entry in data["items"]


def test_a_long_page_of_categories_loses_whole_categories():
    data = checked(answers.CATALOG_BROWSE, categories(10, length=40, children=1))
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.CATALOG_BROWSE, data)
    count = len(result["items"])
    assert 0 < count < 10
    assert result["items"] == data["items"][:count]
    assert result["items_not_kept"] == 10 - count
    assert result["uncategorised"] == 0


def test_one_category_with_too_many_children_keeps_its_name_and_loses_children_from_the_end():
    data = checked(answers.CATALOG_BROWSE, categories(1, length=60, children=20))
    result = kept(answers.CATALOG_BROWSE, data)
    kept_category = result["items"][0]
    assert kept_category["ref"] == "10" and kept_category["name"] == data["items"][0]["name"]
    count = len(kept_category["children"])
    assert kept_category["children"] == data["items"][0]["children"][:count]
    assert kept_category["children_not_kept"] == 20 - count
    assert "items_not_kept" not in result


def test_a_page_with_no_products_keeps_a_suggestion():
    data = checked(answers.CATALOG_SEARCH, products(0, length=200, suggestions=5))
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.CATALOG_SEARCH, data)
    assert result["items"] == []
    count = len(result["suggestions"])
    assert count >= 1
    assert result["suggestions"] == data["suggestions"][:count]
    assert result["suggestions_not_kept"] == 5 - count


def test_products_go_before_suggestions():
    data = checked(answers.CATALOG_SEARCH, products(10, length=60, suggestions=5))
    result = kept(answers.CATALOG_SEARCH, data)
    assert len(result["items"]) >= 1
    assert result["items_not_kept"] == 10 - len(result["items"])
    assert result["suggestions"] == data["suggestions"]
    assert "suggestions_not_kept" not in result


def test_a_page_never_reads_as_none():
    for role, data in ((answers.CATALOG_SEARCH, products(10, length=200, suggestions=5)),
                       (answers.CATALOG_BROWSE, categories(10, length=200, children=5))):
        result = kept(role, checked(role, data))
        assert result["items"] or result.get("items_not_kept")
        assert result["total"] == 10


def test_a_long_list_of_orders_loses_whole_orders():
    data = {"total": 10, "page": 1, "pages": 1, "items": [order(f"SO-{index}-" + "X" * 95) for index in range(10)]}
    data = checked(answers.ORDERS_LIST, data)
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.ORDERS_LIST, data)
    count = len(result["items"])
    assert 0 < count < 10
    assert result["items"] == data["items"][:count]
    assert result["items_not_kept"] == 10 - count


# -- one product or one order ----------------------------------------------------------


def test_one_product_loses_its_description_first():
    data = checked(answers.CATALOG_ITEM, item(3, length=100, description="D" * 500))
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    without = {key: value for key, value in data.items() if key != "description"}
    assert len(trim.as_text(without)) <= trim.MAX_KEPT_CHARS
    result = kept(answers.CATALOG_ITEM, data)
    assert "description" not in result
    assert result["description_not_kept"] is True
    assert result["variants"] == data["variants"]
    assert "variants_not_kept" not in result


def test_one_product_then_loses_variants_from_the_end_and_says_how_many():
    data = checked(answers.CATALOG_ITEM, item(10, length=60, description="D" * 500))
    result = kept(answers.CATALOG_ITEM, data)
    assert "description" not in result and result["description_not_kept"] is True
    count = len(result["variants"])
    assert 0 < count < 10
    assert result["variants"] == data["variants"][:count]
    assert result["variants_not_kept"] == 10 - count
    assert result["name"] == data["name"] and result["price"] == data["price"]


def test_one_product_without_a_description_goes_straight_to_variants():
    data = checked(answers.CATALOG_ITEM, item(10, length=60, description=None))
    result = kept(answers.CATALOG_ITEM, data)
    assert "description_not_kept" not in result
    assert result["variants_not_kept"] == 10 - len(result["variants"])


def test_one_order_loses_lines_from_the_end_and_says_how_many():
    data = checked(answers.ORDERS_STATUS, order_detail(10, length=60))
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.ORDERS_STATUS, data)
    count = len(result["lines"])
    assert 0 < count < 10
    assert result["lines"] == data["lines"][:count]
    assert result["lines_not_kept"] == 10 - count
    assert result["total"] == data["total"] and result["status"] == "shipped"


def test_the_counts_withheld_from_categories_stay_after_trimming():
    data = categories(10, length=40, children=2)
    for entry in data["items"]:
        entry["children"][1]["restricted"] = "alcohol"
    data["items"][9]["restricted"] = "tobacco"
    withheld = answers.withhold_restricted(answers.CATALOG_BROWSE, checked(answers.CATALOG_BROWSE, data), ())
    assert withheld.forbidden_seen is True
    data = withheld.data
    assert (data["withheld"], data["children_withheld"]) == (1, 9)
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.CATALOG_BROWSE, data)
    assert 0 < len(result["items"]) < 9 and result["items_not_kept"] == 9 - len(result["items"])
    assert (result["withheld"], result["children_withheld"], result["total"]) == (1, 9, 10)
    assert [entry["available_items"] for entry in result["items"]] == [8] * len(result["items"])


def test_the_counts_withheld_from_products_stay_after_trimming():
    data = products(10, total=25, length=60, suggestions=3)
    for index in (1, 4, 7):
        data["items"][index]["restricted"] = "alcohol"
    data["suggestions"][2]["restricted"] = "prescription"
    withheld = answers.withhold_restricted(answers.CATALOG_SEARCH, checked(answers.CATALOG_SEARCH, data), ())
    data = withheld.data
    assert (len(data["items"]), data["withheld"], data["suggestions_withheld"]) == (7, 3, 1)
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.CATALOG_SEARCH, data)
    assert result["items_not_kept"] == 7 - len(result["items"]) > 0
    assert (result["withheld"], result["suggestions_withheld"], result["total"]) == (3, 1, 25)


def test_a_page_all_withheld_still_says_so_after_trimming():
    data = products(4, length=200, suggestions=5)
    for entry in data["items"]:
        entry["restricted"] = "otc_medicine"
    data = answers.withhold_restricted(answers.CATALOG_SEARCH, checked(answers.CATALOG_SEARCH, data), ()).data
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.CATALOG_SEARCH, data)
    assert result["items"] == [] and result["withheld"] == 4 and result["total"] == 4
    assert result["suggestions_not_kept"] > 0


def test_a_refund_is_kept_whole():
    data = checked(answers.REFUNDS_STATUS, {"ref": "RF-88", "order": "SO-1024", "status": "submitted",
                                            "amount": money(), "submitted_on": "2026-12-30"})
    assert kept(answers.REFUNDS_STATUS, data) == data


# -- a delivery quote and a cart link (CHAT-TASK-208) ----------------------------------


def option(ref, length=20):
    return {"ref": ref, "name": name(length), "fee": money("8.00"), "free_from": money("150.00"),
            "estimated_days_min": 2, "estimated_days_max": 5}


def quote(count=1, length=20):
    return {"delivers": True, "pickup": True, "options": [option(f"o{index}", length) for index in range(count)]}


LINES = {"lines": [{"item": str(300 + index), "quantity": 1} for index in range(20)]}


def link_share(problems=0):
    data = {"link": None, "url": None, "expires_at": None, "pay_within_minutes": None, "subtotal": None,
            "problems": [{"line": index + 1, "reason": "variant_needed"} for index in range(problems)]}
    if not problems:
        data = {"link": "c_5f0c9b7e2a4d4c1f8e3b6a9d7c2e1f40",
                "url": "https://shop.example.com/cart?c=c_5f0c9b7e2a4d4c1f8e3b6a9d7c2e1f40",
                "expires_at": "2027-01-06T08:00:00Z", "pay_within_minutes": 15, "subtotal": money("25.80"),
                "problems": []}
    return answers.without_link(checked(answers.ORDERING_LINK, data, LINES))


def test_a_quote_and_a_link_that_fit_are_kept_as_they_came():
    for role, data in ((answers.DELIVERY_QUOTE, checked(answers.DELIVERY_QUOTE, quote(5))),
                       (answers.DELIVERY_QUOTE, checked(answers.DELIVERY_QUOTE,
                                                        {"delivers": False, "pickup": False, "options": []})),
                       (answers.ORDERING_LINK, link_share()),
                       (answers.ORDERING_LINK, link_share(20))):
        assert len(trim.as_text(data)) <= trim.MAX_KEPT_CHARS
        assert kept(role, data) == data


def test_a_long_quote_loses_whole_options_from_the_end_and_says_how_many():
    data = checked(answers.DELIVERY_QUOTE, quote(5, length=200))
    assert len(trim.as_text(data)) > trim.MAX_KEPT_CHARS
    result = kept(answers.DELIVERY_QUOTE, data)
    count = len(result["options"])
    assert 0 < count < 5
    assert result["options"] == data["options"][:count]
    assert result["options_not_kept"] == 5 - count
    assert (result["delivers"], result["pickup"]) == (True, True)


def test_as_few_options_as_possible_are_dropped():
    data = checked(answers.DELIVERY_QUOTE, quote(5, length=200))
    result = kept(answers.DELIVERY_QUOTE, data)
    one_more = copy.deepcopy(result)
    one_more["options"] = data["options"][:len(result["options"]) + 1]
    one_more["options_not_kept"] -= 1
    assert len(trim.as_text(one_more)) > trim.MAX_KEPT_CHARS


def test_a_long_link_share_loses_whole_problems_from_the_end_and_says_how_many():
    data = link_share(20)
    before = copy.deepcopy(data)
    result = trim.trim_answer(answers.ORDERING_LINK, data, limit=400)
    assert data == before
    assert len(trim.as_text(result)) <= 400
    count = len(result["problems"])
    assert 0 < count < 20
    assert result["problems"] == data["problems"][:count]
    assert result["problems_not_kept"] == 20 - count
    assert result["link_ready"] is False and "url" not in result and "link" not in result


def test_a_link_share_never_reads_as_no_problems():
    result = trim.trim_answer(answers.ORDERING_LINK, link_share(20), limit=10)
    assert result["problems"] == [] and result["problems_not_kept"] == 20
    assert result["link_ready"] is False
