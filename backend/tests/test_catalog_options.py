import pytest

from app.integrations import answers
from app.services import catalog_options, outbox, whatsapp

A_PHONE = "60123456789"
BROWSE, SEARCH, ITEM = answers.CATALOG_BROWSE, answers.CATALOG_SEARCH, answers.CATALOG_ITEM


def _category(ref, en, available=5, children=None, **names):
    category = {"ref": ref, "name": {"en": en, **names}, "available_items": available}
    if children is not None:
        category["children"] = children
    return category


def _categories(*items, page=1, pages=1):
    return {"kind": "categories", "uncategorised": 0, "total": len(items), "page": page, "pages": pages,
            "items": list(items)}


def _product(ref, en, amount="12.90", currency="MYR", tax="included", stock="in", quantity=None, **names):
    product = {"ref": ref, "name": {"en": en, **names}, "price": {"amount": amount, "currency": currency},
               "tax": tax, "stock": stock, "restricted": None}
    if quantity is not None:
        product["quantity"] = quantity
    return product


def _products(*items, page=1, pages=1, total=None, suggestions=()):
    return {"kind": "products", "total": len(items) if total is None else total, "page": page, "pages": pages,
            "items": list(items), "suggestions": list(suggestions)}


def _rows(choices):
    return [(row["id"], row["title"], row.get("description")) for row in choices.rows]


@pytest.fixture
def _outbox():
    outbox.begin()
    yield


def _queued():
    return list(outbox._pending.get() or [])


# -- what is listed ----------------------------------------------------------------


def test_the_categories_in_stock_are_listed_with_their_counts():
    choices = catalog_options.choices_for(_categories(
        _category("15", "Personal Care", 38, []), _category("20", "Snacks", 0, []), _category("30", "Drinks", 1, [])))

    assert _rows(choices) == [("catalog:category:15", "Personal Care", "38 products"),
                              ("catalog:category:30", "Drinks", "1 product")]
    assert (choices.button, choices.section_title) == ("View categories", "View categories")
    assert choices.body == "Tap a category to see what is in it."


def test_fewer_than_two_top_categories_in_stock_lists_the_level_below():
    children = [_category(str(n), f"Kind {n}", n % 3) for n in range(100, 120)]
    choices = catalog_options.choices_for(_categories(_category("1", "Everything", 30, children),
                                                      _category("2", "Nothing", 0, [_category("9", "Old", 4)])))

    # Only those in stock, only under a top category in stock, at most ten; the body gives no total.
    wanted = [child for child in children if child["available_items"]][:10]
    assert len(wanted) == 10
    assert [row[0] for row in _rows(choices)] == [f"catalog:category:{child['ref']}" for child in wanted]
    assert choices.body == "Tap a category to see what is in it."


def test_a_page_of_products_is_listed_with_price_and_stock():
    checked = answers.check_answer(SEARCH, _products(_product("301", "Colgate Total 150g", quantity=40),
                                                     _product("302", "Darlie 160g", amount="9.5", stock="out")))
    choices = catalog_options.choices_for(checked.data, "en")

    assert _rows(choices) == [("catalog:item:301", "Colgate Total 150g", "RM 12.90 · 40 in stock"),
                              ("catalog:item:302", "Darlie 160g", "RM 9.50 · Out of stock")]
    assert (choices.button, choices.section_title) == ("View products", "View products")
    assert choices.body == "Tap a product to see its price and stock."


def test_a_search_with_nothing_found_lists_the_suggestions_in_stock():
    answer = _products(suggestions=[_category("15", "Personal Care", 38), _category("16", "Empty", 0),
                                    _category("17", "Home", 2)])

    choices = catalog_options.choices_for(answer)

    assert [row[0] for row in _rows(choices)] == ["catalog:category:15", "catalog:category:17"]
    assert choices.body == "Tap a category to see what is in it."


@pytest.mark.parametrize("answer", [
    _categories(_category("15", "Personal Care", 38, [])),
    _categories(_category("15", "Personal Care", 38, [_category("16", "Oral Care", 8)])),
    _products(_product("301", "Colgate")),
    _products(suggestions=[_category("15", "Personal Care", 3)]),
    _products(),
    None,
])
def test_fewer_than_two_rows_make_no_list(answer):
    assert catalog_options.choices_for(answer) is None


def test_no_list_is_made_without_an_outbox():
    answer = _products(_product("301", "Colgate"), _product("302", "Darlie"))

    assert catalog_options.offer(SEARCH, answer) is False
    assert not outbox.available()


def test_the_list_goes_out_behind_the_reply(_outbox):
    assert catalog_options.offer(SEARCH, _products(_product("301", "Colgate"), _product("302", "Darlie"))) is True

    (message,) = outbox.drain(A_PHONE)
    assert message["interactive"]["type"] == "list"
    (section,) = message["interactive"]["action"]["sections"]
    assert [row["id"] for row in section["rows"]] == ["catalog:item:301", "catalog:item:302"]


# -- withdrawing the lists before -------------------------------------------------


def _old_erp_lists_and_a_file():
    outbox.add(outbox.Choices("Tap a category", "View categories", "Categories", [{"id": "category:1", "title": "A"}]))
    outbox.add(outbox.Attachment("media-1", "INV-1.pdf", "Your invoice"))
    outbox.add(outbox.Choices("Tap one", "View products", "Products", [{"id": "sku:1", "title": "B"}]))
    outbox.add(outbox.FlowForm("Fill this in", "flow-1", "token", "Open", "FIRST", {}))


@pytest.mark.parametrize("role, answer", [
    (SEARCH, _products(_product("301", "Colgate"), _product("302", "Darlie"))),
    (BROWSE, _categories(_category("15", "Personal Care", 3, []), _category("17", "Home", 2, []))),
])
def test_a_new_list_replaces_every_list_before_and_leaves_files_and_forms(role, answer, _outbox):
    _old_erp_lists_and_a_file()
    catalog_options.offer(SEARCH, _products(_product("1", "Old one"), _product("2", "Old two")))

    catalog_options.offer(role, answer)

    queued = _queued()
    assert [type(item) for item in queued] == [outbox.Attachment, outbox.FlowForm, outbox.Choices]
    assert queued[-1] == catalog_options.choices_for(answer)


@pytest.mark.parametrize("role, answer", [
    (ITEM, answers.check_answer(ITEM, {**_product("301", "Colgate"), "variants": []}).data),
    (ITEM, None),
    (SEARCH, _products(_product("301", "Colgate"))),
    (SEARCH, _products()),
    (BROWSE, _categories()),
])
def test_one_item_one_row_or_nothing_found_still_withdraws_the_lists_before(role, answer, _outbox):
    _old_erp_lists_and_a_file()

    assert catalog_options.offer(role, answer) is False

    assert [type(item) for item in _queued()] == [outbox.Attachment, outbox.FlowForm]


def test_another_role_leaves_the_lists_alone(_outbox):
    _old_erp_lists_and_a_file()

    catalog_options.offer(answers.ORDERS_LIST, _products(_product("301", "A"), _product("302", "B")))

    assert len(_queued()) == 4


def test_only_the_last_list_is_kept(_outbox):
    _old_erp_lists_and_a_file()
    catalog_options.offer(SEARCH, _products(_product("301", "Colgate"), _product("302", "Darlie")))
    outbox.add(outbox.Choices("Tap one", "View products", "Products", [{"id": "sku:9", "title": "C"}]))

    outbox.keep_last_choices()

    queued = _queued()
    assert [type(item) for item in queued] == [outbox.Attachment, outbox.FlowForm, outbox.Choices]
    assert queued[-1].rows == [{"id": "sku:9", "title": "C"}]


@pytest.mark.parametrize("ours_first", [True, False])
def test_the_last_list_is_kept_whichever_came_first(ours_first, _outbox):
    ours = catalog_options.choices_for(_products(_product("301", "Colgate"), _product("302", "Darlie")))
    erp = outbox.Choices("Tap one", "View products", "Products", [{"id": "sku:9", "title": "C"}])
    first, last = (ours, erp) if ours_first else (erp, ours)
    outbox.add(first)
    outbox.add(outbox.Attachment("media-1", "INV-1.pdf", ""))
    outbox.add(last)

    outbox.keep_last_choices()

    assert _queued() == [outbox.Attachment("media-1", "INV-1.pdf", ""), last]


def test_keeping_the_last_list_with_none_or_no_outbox_changes_nothing(_outbox):
    outbox.add(outbox.Attachment("media-1", "INV-1.pdf", ""))
    outbox.keep_last_choices()
    outbox.withdraw_all_choices()
    assert len(_queued()) == 1

    outbox.close()
    outbox.keep_last_choices()
    outbox.withdraw_all_choices()
    assert not outbox.available()


# -- the fixed words --------------------------------------------------------------


EXPECTED_WORDS = {
    "zh": ["看分类", "点一个分类，看里面有什么。", "看商品", "点一个商品，看价钱和库存。", "第 {page} 页，共 {pages} 页。",
           "回复「还有吗」看下一页。", "{n} 款", "{n} 款", "有货 {n}", "有货", "只剩 {n}", "快卖完", "缺货", "可预订", "未含税"],
    "en": ["View categories", "Tap a category to see what is in it.", "View products",
           "Tap a product to see its price and stock.", "Page {page} of {pages}.", 'Reply "more" for the next page.',
           "{n} products", "{n} product", "{n} in stock", "In stock", "Only {n} left", "Low stock", "Out of stock",
           "Can be booked", "before tax"],
    "ms": ["Lihat kategori", "Tekan satu kategori untuk melihat isinya.", "Lihat produk",
           "Tekan satu produk untuk melihat harga dan stoknya.", "Halaman {page} daripada {pages}.",
           'Balas "lagi" untuk halaman seterusnya.', "{n} produk", "{n} produk", "{n} dalam stok", "Ada stok",
           "Tinggal {n}", "Stok hampir habis", "Stok habis", "Boleh ditempah", "belum termasuk cukai"],
}
KEYS = ["categories", "categories_body", "products", "products_body", "page", "more", "count", "count_one",
        "in_n", "in", "low_n", "low", "out", "bookable", "excluded"]


@pytest.mark.parametrize("language", ["zh", "en", "ms"])
def test_every_fixed_word_is_the_table_s(language):
    assert catalog_options.WORDS[language] == dict(zip(KEYS, EXPECTED_WORDS[language], strict=True))


@pytest.mark.parametrize("language, body, button, count", [
    ("zh", "点一个分类，看里面有什么。第 2 页，共 3 页。回复「还有吗」看下一页。", "看分类", "3 款"),
    ("ms", "Tekan satu kategori untuk melihat isinya. Halaman 2 daripada 3. Balas \"lagi\" untuk halaman seterusnya.",
     "Lihat kategori", "3 produk"),
    ("en", 'Tap a category to see what is in it. Page 2 of 3. Reply "more" for the next page.', "View categories",
     "3 products"),
    ("fr", 'Tap a category to see what is in it. Page 2 of 3. Reply "more" for the next page.', "View categories",
     "3 products"),
    (None, 'Tap a category to see what is in it. Page 2 of 3. Reply "more" for the next page.', "View categories",
     "3 products"),
])
def test_the_words_are_in_the_conversation_s_language_or_english(language, body, button, count):
    answer = _categories(_category("1", "Care", 3, [], zh="护理"), _category("2", "Home", 3, []), page=2, pages=3)

    choices = catalog_options.choices_for(answer, language)

    assert (choices.body, choices.button, choices.section_title) == (body, button, button)
    assert choices.rows[0]["description"] == count
    assert choices.rows[0]["title"] == ("护理" if language == "zh" else "Care")
    assert choices.rows[1]["title"] == "Home"


def test_the_last_page_says_which_page_but_not_to_ask_for_more():
    answer = _products(_product("1", "A"), _product("2", "B"), page=3, pages=3, total=22)

    assert catalog_options.choices_for(answer).body == "Tap a product to see its price and stock. Page 3 of 3."


# -- long names -------------------------------------------------------------------


def test_a_long_name_leads_the_second_line_and_the_price_and_stock_are_never_cut():
    long = "Colgate Total Advanced Whitening Toothpaste With Extra Fresh Mint Flavour 150g Family Pack"
    answer = _products(_product("301", long, amount="1234.5", tax="excluded", stock="low", quantity=3),
                       _product("302", "Sensodyne Repair and Protect 100g"))

    first, second = catalog_options.choices_for(answer).rows

    details = "RM 1234.50 · before tax · Only 3 left"
    assert len(first["title"]) <= whatsapp.MAX_ROW_TITLE_CHARS
    assert first["title"].startswith("Colgate Total")
    assert len(first["description"]) <= whatsapp.MAX_ROW_DESCRIPTION_CHARS
    assert first["description"].endswith(" · " + details)
    assert first["description"].startswith(long[:20])
    assert second["description"] == "Sensodyne Repair and Protect 100g · RM 12.90 · In stock"


def test_a_long_category_name_leads_its_count():
    choices = catalog_options.choices_for(_categories(_category("1", "Household Cleaning and Laundry Supplies", 8, []),
                                                      _category("2", "Snacks", 2, [])))

    assert choices.rows[0]["description"] == "Household Cleaning and Laundry Supplies · 8 products"
    assert choices.rows[1] == {"id": "catalog:category:2", "title": "Snacks", "description": "2 products"}


# -- prices and stock -------------------------------------------------------------


@pytest.mark.parametrize("price, tax, line", [
    ({"amount": "12", "currency": "MYR"}, "included", "RM 12.00 · In stock"),
    ({"amount": "12.9", "currency": "SGD"}, "none", "SGD 12.90 · In stock"),
    ({"from": {"amount": "10", "currency": "MYR"}, "to": {"amount": "15.5", "currency": "MYR"}}, "included",
     "RM 10.00–15.50 · In stock"),
    ({"from": {"amount": "0.5", "currency": "USD"}, "to": {"amount": "1", "currency": "USD"}}, "excluded",
     "USD 0.50–1.00 · before tax · In stock"),
    ({"amount": "18.90", "currency": "MYR"}, "excluded", "RM 18.90 · before tax · In stock"),
])
def test_every_price_has_two_decimals(price, tax, line):
    answer = _products({**_product("1", "A", tax=tax), "price": price}, _product("2", "B"))

    assert catalog_options.choices_for(answer).rows[0]["description"] == line


@pytest.mark.parametrize("stock, quantity, said", [
    ("in", 40, "40 in stock"),
    ("in", None, "In stock"),
    ("low", 2, "Only 2 left"),
    ("low", None, "Low stock"),
    ("out", 0, "Out of stock"),
    ("out", None, "Out of stock"),
    ("bookable", None, "Can be booked"),
])
def test_each_way_of_saying_stock(stock, quantity, said):
    answer = _products(_product("1", "A", stock=stock, quantity=quantity), _product("2", "B"))

    assert catalog_options.choices_for(answer).rows[0]["description"] == f"RM 12.90 · {said}"


# -- what the other side wrote -----------------------------------------------------


def test_line_breaks_control_and_unseen_characters_are_taken_out_of_names():
    answer = _products(_product("1", "Colgate\nTotal\t​150g‮\x07"), _product("2", "B"))

    assert catalog_options.choices_for(answer).rows[0]["title"] == "Colgate Total 150g"


def test_a_name_left_empty_is_english_and_one_with_no_name_at_all_is_left_off():
    answer = _products(_product("1", "Colgate", zh="​‍"), _product("2", "​\n", zh="⁠"),
                       _product("3", "Darlie", zh="黑人"))

    rows = _rows(catalog_options.choices_for(answer, "zh"))

    assert [(row_id, title) for row_id, title, _ in rows] == [("catalog:item:1", "Colgate"), ("catalog:item:3", "黑人")]


def test_a_ref_twice_keeps_its_first_row():
    answer = _products(_product("1", "First"), _product("2", "Other"), _product("1", "Second"))

    rows = _rows(catalog_options.choices_for(answer))

    assert [(row_id, title) for row_id, title, _ in rows] == [("catalog:item:1", "First"), ("catalog:item:2", "Other")]


def test_a_ref_of_a_hundred_characters_makes_an_id_within_the_channel_s_limit():
    ref = "A" * 100
    answer = _products(_product(ref, "A"), _product("2", "B"))
    categories = _categories(_category(ref, "A", 1, []), _category("2", "B", 1, []))

    for choices in (catalog_options.choices_for(answer), catalog_options.choices_for(categories)):
        assert all(len(row["id"]) <= 200 for row in choices.rows)
        assert choices.rows[0]["id"].endswith(ref)


# -- taps -------------------------------------------------------------------------


def test_a_tapped_category_is_the_sentence_the_server_writes():
    assert catalog_options.tapped("catalog:category:16", "Oral\nCare​") == (
        "Show me the products in the category Oral Care (ref 16).")


def test_a_tapped_product_is_the_sentence_the_server_writes():
    assert catalog_options.tapped("catalog:item:SKU-301.a_b:c", "Colgate Total 150g") == (
        "Tell me about the product Colgate Total 150g (ref SKU-301.a_b:c).")


def test_a_listed_row_tapped_back_reads_as_the_name_on_it():
    choices = catalog_options.choices_for(_products(_product("301", "真人 Colgate", zh="高露洁"), _product("2", "B")), "zh")
    row = choices.rows[0]

    assert catalog_options.tapped(row["id"], row["title"]) == "Tell me about the product 高露洁 (ref 301)."


@pytest.mark.parametrize("row_id", [
    "catalog:item:", "catalog:item:" + "A" * 101, "catalog:item:30 1", "catalog:item:301)", "catalog:category:é",
    "catalog:item:301\n", "catalog:brand:301", "catalog:301", "sku:12", "category:5", "", None, 301,
])
def test_a_row_that_breaks_the_rules_or_is_not_ours_is_not_a_tap(row_id):
    assert catalog_options.tapped(row_id, "Colgate") is None
