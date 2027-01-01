"""The content document's rules (CHAT-TASK-223; DESIGN_SELF_SERVICE_CONTENT.md 15.2, 15.3)."""
import copy
import hashlib
import itertools
import json

import pytest

from app.content import document as doc

COMPANY, HOURS, PRODUCTS, FAQ, POLICIES, VOICE = doc.SECTIONS


def _ids(start=1):
    numbers = itertools.count(start)
    return lambda: f"{next(numbers):012x}"


def _fixed(*values):
    given = iter(values)
    return lambda: next(given)


def _product(name="Kopi O", **fields):
    return {"name": name, "restricted": None, **fields}


def _save(section, raw, document=None, *, username="alice", make_id=None):
    return doc.replace_section(document or doc.empty_document(), section, raw,
                               username=username, make_id=make_id or _ids())


def _refused(section, raw, document=None):
    with pytest.raises(doc.InvalidContent) as caught:
        _save(section, raw, document)
    assert all(problem.section == section for problem in caught.value.problems)
    return [(problem.code, problem.index, problem.field) for problem in caught.value.problems]


# --- Each section: taken, and refused ---------------------------------------


def test_every_section_takes_a_good_one():
    document = _save(COMPANY, {"name": "Kedai Kopi 阿明", "about": "Since 1988.\nKopi terbaik 😋",
                               "addresses": ["Lot 1, Jalan Ampang", "槟城乔治市 2 号"], "phone": "+60 3-1234 5678",
                               "email": "hi@example.my", "website": "https://example.my"})
    document = _save(HOURS, {"regular": "Isnin–Jumaat 8am–6pm", "holidays": "公众假期休息"}, document)
    document = _save(PRODUCTS, [_product("Kopi O", category="Minuman", price="RM 2.50 起",
                                         description="Tanpa gula", restricted="unset")], document)
    document = _save(FAQ, [{"question": "Ada parking?", "answer": "有，门口就有。"}], document)
    document = _save(POLICIES, [{"title": "Delivery", "text": "Free above RM 50."}], document)
    document = _save(VOICE, {"name": "Amin", "tone": "short", "handover_topics": ["退款", "complaints"]}, document)

    assert document[COMPANY]["addresses"] == ["Lot 1, Jalan Ampang", "槟城乔治市 2 号"]
    assert document[COMPANY]["about"] == "Since 1988.\nKopi terbaik 😋"
    assert document[HOURS]["holidays"] == "公众假期休息"
    assert document[PRODUCTS][0] == {"id": "000000000001", "name": "Kopi O", "category": "Minuman",
                                     "price": "RM 2.50 起", "description": "Tanpa gula", "restricted": "unset",
                                     "source": {"kind": "typed", "by": "alice"}}
    assert document[FAQ][0]["answer"] == "有，门口就有。"
    assert document[POLICIES][0]["text"] == "Free above RM 50."
    assert document[VOICE] == {"name": "Amin", "tone": "short", "handover_topics": ["退款", "complaints"]}


def test_what_may_be_empty_is_empty_when_left_out():
    document = _save(COMPANY, {})
    document = _save(HOURS, {}, document)
    document = _save(VOICE, {}, document)
    assert document == doc.empty_document()
    assert _save(PRODUCTS, [_product("Teh")])[PRODUCTS][0]["category"] == ""


LONGEST = [
    (COMPANY, lambda t: {"name": t}, 100, None, "name"),
    (COMPANY, lambda t: {"about": t}, 1000, None, "about"),
    (COMPANY, lambda t: {"addresses": [t]}, 300, None, "addresses"),
    (COMPANY, lambda t: {"phone": t}, 50, None, "phone"),
    (COMPANY, lambda t: {"email": t}, 254, None, "email"),
    (COMPANY, lambda t: {"website": t}, 500, None, "website"),
    (HOURS, lambda t: {"regular": t}, 1000, None, "regular"),
    (HOURS, lambda t: {"holidays": t}, 1000, None, "regular"),
    (PRODUCTS, lambda t: [_product(), _product(t)], 200, 2, "name"),
    (PRODUCTS, lambda t: [_product(category=t)], 100, 1, "category"),
    (PRODUCTS, lambda t: [_product(price=t)], 200, 1, "price"),
    (PRODUCTS, lambda t: [_product(description=t)], 1000, 1, "description"),
    (FAQ, lambda t: [{"question": t, "answer": "Ya"}], 500, 1, "question"),
    (FAQ, lambda t: [{"question": "Ada?", "answer": t}], 2000, 1, "answer"),
    (POLICIES, lambda t: [{"title": t, "text": "Percuma"}], 100, 1, "title"),
    (POLICIES, lambda t: [{"title": "送货", "text": t}], 3000, 1, "text"),
    (VOICE, lambda t: {"name": t}, 50, None, "name"),
    (VOICE, lambda t: {"handover_topics": [t]}, 100, None, "handover_topics"),
]


@pytest.mark.parametrize("section, build, longest, index, field", LONGEST)
def test_each_length_limit_holds_to_the_code_point(section, build, longest, index, field):
    _save(section, build("字" * (longest - 1) + "😀"))
    assert _refused(section, build("字" * longest + "😀")) == [(doc.TOO_LONG, index, field)]


def test_the_two_hours_fields_count_together():
    _save(HOURS, {"regular": "a" * 600, "holidays": "b" * 400})
    assert _refused(HOURS, {"regular": "a" * 600, "holidays": "b" * 401}) == [(doc.TOO_LONG, None, "regular")]


MOST = [
    (COMPANY, lambda n: {"addresses": [f"Lot {i}" for i in range(n)]}, 10, "addresses"),
    (VOICE, lambda n: {"handover_topics": [f"topic {i}" for i in range(n)]}, 20, "handover_topics"),
    (PRODUCTS, lambda n: [_product(f"item {i}") for i in range(n)], 500, None),
    (FAQ, lambda n: [{"question": f"q{i}", "answer": "a"} for i in range(n)], 200, None),
    (POLICIES, lambda n: [{"title": f"t{i}", "text": "x"} for i in range(n)], 20, None),
]


@pytest.mark.parametrize("section, build, most, field", MOST)
def test_each_count_limit_holds(section, build, most, field):
    _save(section, build(most))
    assert _refused(section, build(most + 1)) == [(doc.TOO_MANY, None, field)]


def test_empty_and_repeated_list_entries_go_before_counting():
    addresses = [f"Lot {i}" for i in range(10)] + ["  ", "Lot  0", ""]
    assert _save(COMPANY, {"addresses": addresses})[COMPANY]["addresses"] == [f"Lot {i}" for i in range(10)]
    topics = ["退款", " 退款 ", "", "refund"]
    assert _save(VOICE, {"handover_topics": topics})[VOICE]["handover_topics"] == ["退款", "refund"]


@pytest.mark.parametrize("section, raw, index, field", [
    (PRODUCTS, [{"restricted": None}], 1, "name"),
    (PRODUCTS, [_product(), _product(" \n\t ")], 2, "name"),
    (FAQ, [{"question": "Ada parking?"}], 1, "answer"),
    (FAQ, [{"question": "", "answer": "Ada"}], 1, "question"),
    (POLICIES, [{"title": "退换"}], 1, "text"),
    (POLICIES, [{"title": "Delivery", "text": "   "}], 1, "text"),
    (POLICIES, [{"text": "Free"}], 1, "title"),
])
def test_required_fields(section, raw, index, field):
    assert _refused(section, raw) == [(doc.REQUIRED, index, field)]


@pytest.mark.parametrize("section, raw, index, field", [
    (COMPANY, [], None, None),
    (COMPANY, {"name": 5}, None, "name"),
    (COMPANY, {"addresses": "Lot 1"}, None, "addresses"),
    (COMPANY, {"addresses": ["Lot 1", 2]}, None, "addresses"),
    (HOURS, {"regular": None}, None, "regular"),
    (HOURS, "8am-6pm", None, None),
    (PRODUCTS, {"name": "Kopi"}, None, None),
    (PRODUCTS, ["Kopi"], 1, None),
    (PRODUCTS, [_product(price=5.9)], 1, "price"),
    (PRODUCTS, [_product(restricted=1)], 1, "restricted"),
    (PRODUCTS, [_product(id=7)], 1, "id"),
    (FAQ, [{"question": ["q"], "answer": "a"}], 1, "question"),
    (POLICIES, "送货", None, None),
    (VOICE, {"tone": None}, None, "tone"),
    (VOICE, {"handover_topics": [None]}, None, "handover_topics"),
])
def test_wrong_types(section, raw, index, field):
    assert _refused(section, raw) == [(doc.WRONG_TYPE, index, field)]


@pytest.mark.parametrize("section, raw, index", [
    (COMPANY, {"name": "Acuven", "sources": {"name": {"kind": "file", "name": "a.pdf", "page": 1}}}, None),
    (COMPANY, {"fax": "03-1234"}, None),
    (HOURS, {"regular": "8am", "sources": {}}, None),
    (PRODUCTS, [_product(source={"kind": "typed", "by": "mallory"})], 1),
    (PRODUCTS, [_product(), _product(stock=3)], 2),
    (FAQ, [{"question": "q", "answer": "a", "source": {"kind": "typed", "by": "mallory"}}], 1),
    (POLICIES, [{"title": "t", "text": "x", "source": {}}], 1),
    (VOICE, {"sources": {}}, None),
])
def test_unknown_fields_and_sources_from_the_browser(section, raw, index):
    assert _refused(section, raw) == [(doc.UNKNOWN_FIELD, index, None)]


@pytest.mark.parametrize("section, raw, index, field", [
    (VOICE, {"tone": "loud"}, None, "tone"),
    (VOICE, {"tone": "Warm"}, None, "tone"),
    (PRODUCTS, [_product(restricted="food")], 1, "restricted"),
    (PRODUCTS, [_product(restricted="")], 1, "restricted"),
])
def test_values_not_known(section, raw, index, field):
    assert _refused(section, raw) == [(doc.BAD_VALUE, index, field)]


def test_a_lone_surrogate_is_refused():
    assert _refused(PRODUCTS, [_product("Kopi \ud83d")]) == [(doc.BAD_TEXT, 1, "name")]
    assert _refused(COMPANY, {"addresses": ["\udc00"]}) == [(doc.BAD_TEXT, None, "addresses")]


def test_every_problem_is_listed_up_to_fifty():
    problems = _refused(PRODUCTS, [{"name": "", "restricted": None}, _product(price=3, stock=1)])
    assert problems == [(doc.REQUIRED, 1, "name"), (doc.UNKNOWN_FIELD, 2, None), (doc.WRONG_TYPE, 2, "price")]
    assert len(_refused(PRODUCTS, [{"restricted": None}] * 60)) == doc.MAX_PROBLEMS


def test_a_refusal_holds_no_word_of_the_content():
    raw = [_product("秘密 SECRET" * 30, SECRET_FIELD="SECRET 秘密", price=["SECRET"])]
    with pytest.raises(doc.InvalidContent) as caught:
        _save(PRODUCTS, raw)
    told = str(caught.value) + repr(caught.value.problems) + json.dumps(
        [problem.as_dict() for problem in caught.value.problems], ensure_ascii=False)
    assert "SECRET" not in told and "秘密" not in told
    assert caught.value.problems[0].as_dict() == {"code": doc.UNKNOWN_FIELD, "section": PRODUCTS,
                                                  "index": 1, "field": None}


def test_a_refused_section_changes_nothing():
    document = _save(FAQ, [{"question": "q", "answer": "a"}])
    before = copy.deepcopy(document)
    _refused(FAQ, [{"question": "q2", "answer": "a2"}, {"question": "", "answer": "x"}], document)
    assert document == before


def test_an_unknown_section_is_no_section():
    with pytest.raises(ValueError):
        _save("menu", {})


# --- Text as 15.2 tidies it -------------------------------------------------


def test_newlines_tabs_and_control_characters():
    text = " Line one\r\nLine\ttwo  \rthree four five\x00\x07\x1b\x7f "
    assert doc.clean_text(text, multiline=True) == "Line one\nLine two\nthree\nfour\nfive"
    assert doc.clean_text(text, multiline=False) == "Line one Line two three four five"


def test_blank_lines_are_at_most_one():
    assert doc.clean_text("a\n\n\nb\n  \n \t\n\nc  \n\nd", multiline=True) == "a\n\nb\n\nc\n\nd"
    assert doc.clean_text("a   b\n  c", multiline=True) == "a   b\n  c"


def test_only_the_long_fields_keep_newlines():
    document = _save(PRODUCTS, [_product("Nasi\nlemak\r\n  biasa", description="Sambal\n\n\n\nsedap\r\n")])
    assert document[PRODUCTS][0]["name"] == "Nasi lemak biasa"
    assert document[PRODUCTS][0]["description"] == "Sambal\n\nsedap"
    document = _save(FAQ, [{"question": "Buka\nbila?", "answer": "8am\n6pm"}])
    assert document[FAQ][0] == {**document[FAQ][0], "question": "Buka bila?", "answer": "8am\n6pm"}
    document = _save(POLICIES, [{"title": "退\n换", "text": "七天\n内"}])
    assert (document[POLICIES][0]["title"], document[POLICIES][0]["text"]) == ("退 换", "七天\n内")
    document = _save(COMPANY, {"name": "A\nB", "about": "A\nB"})
    assert (document[COMPANY]["name"], document[COMPANY]["about"]) == ("A B", "A\nB")
    assert _save(HOURS, {"regular": "Mon\nTue", "holidays": "Raya\nCNY"})[HOURS]["holidays"] == "Raya\nCNY"


@pytest.mark.parametrize("name", [
    "咖啡乌（大）", "Teh tarik kurang manis", "Roti canai + kari ayam", "Kopi ☕ 😋", "家庭 👨‍👩‍👧 套餐",
    "Café crème", "Emoji 👍🏽 skin tone", "Zero​width",
])
def test_languages_and_emoji_stay_as_they_are(name):
    assert _save(PRODUCTS, [_product(name)])[PRODUCTS][0]["name"] == name


def test_length_is_counted_after_tidying():
    _save(PRODUCTS, [_product("  " + "字" * 200 + "\t\n")])
    _save(COMPANY, {"name": "a" + " \n " * 50 + "b" * 98})


# --- Ids and sources --------------------------------------------------------


def test_new_ids_are_random_hex_and_unused_in_the_whole_draft():
    assert doc.ID_PATTERN.fullmatch(doc.new_id())
    document = doc.replace_section(doc.empty_document(), FAQ, [{"question": "q", "answer": "a"}], username="alice")
    assert doc.ID_PATTERN.fullmatch(document[FAQ][0]["id"])

    document = _save(FAQ, [{"question": "q", "answer": "a"}], make_id=_fixed("00000000000a"))
    document = _save(PRODUCTS, [_product("A"), _product("B")], document,
                     make_id=_fixed("00000000000a", "00000000000b", "00000000000b", "00000000000c"))
    assert [p["id"] for p in document[PRODUCTS]] == ["00000000000b", "00000000000c"]


def test_ids_brought_are_kept_and_the_rest_are_new():
    document = _save(PRODUCTS, [_product("A"), _product("B")])
    first, second = (p["id"] for p in document[PRODUCTS])
    document = _save(PRODUCTS, [_product("C"), _product("B", id=second), _product("D", id="")], document,
                     make_id=_ids(100))
    assert [(p["id"], p["name"]) for p in document[PRODUCTS]] == [
        ("000000000064", "C"), (second, "B"), ("000000000065", "D")]
    assert first not in doc.all_ids(document)


def test_unknown_foreign_and_repeated_ids_refuse_the_section():
    document = _save(PRODUCTS, [_product("A")])
    document = _save(FAQ, [{"question": "q", "answer": "a"}], document, make_id=_ids(50))
    product_id, faq_id = document[PRODUCTS][0]["id"], document[FAQ][0]["id"]
    assert _refused(PRODUCTS, [_product(id="ffffffffffff")], document) == [(doc.UNKNOWN_ID, 1, "id")]
    assert _refused(PRODUCTS, [_product(id=faq_id)], document) == [(doc.UNKNOWN_ID, 1, "id")]
    assert _refused(PRODUCTS, [_product(id=product_id), _product(id=product_id)], document) == [
        (doc.DUPLICATE_ID, 2, "id")]


def test_sources_of_typed_items():
    document = _save(PRODUCTS, [_product("A"), _product("B")], username="alice")
    a, b = (p["id"] for p in document[PRODUCTS])
    # Unchanged, once tidied, keeps alice; changed and new are bob's.
    document = _save(PRODUCTS, [_product(" A ", id=a), _product("B", id=b, price="RM 3"), _product("C")], document,
                     username="bob", make_id=_ids(9))
    assert [p["source"] for p in document[PRODUCTS]] == [
        {"kind": "typed", "by": "alice"}, {"kind": "typed", "by": "bob"}, {"kind": "typed", "by": "bob"}]


def _with_file_products():
    document = doc.empty_document()
    document[PRODUCTS] = [
        {"id": "0000000000f1", "name": "Nasi lemak", "category": "", "price": "RM 8", "description": "",
         "restricted": None, "source": {"kind": "file", "name": "menu.pdf", "page": 3}},
        {"id": "0000000000f2", "name": "Teh", "category": "", "price": "RM 2", "description": "",
         "restricted": None, "source": {"kind": "file", "name": "prices.xlsx"}},
    ]
    return document


def test_items_from_a_file_keep_the_file_name_when_edited():
    document = _with_file_products()
    raw = [{"id": "0000000000f1", "name": "Nasi lemak", "price": "RM 8", "restricted": None},
           {"id": "0000000000f2", "name": "Teh", "price": "RM 2", "restricted": "unset"}]
    document = _save(PRODUCTS, raw, document, username="bob")
    assert [p["source"] for p in document[PRODUCTS]] == [
        {"kind": "file", "name": "menu.pdf", "page": 3},
        {"kind": "file", "name": "prices.xlsx", "edited_by": "bob"}]
    raw[1]["price"] = "RM 2.20"
    document = _save(PRODUCTS, raw, document, username="carol")
    assert document[PRODUCTS][1]["source"] == {"kind": "file", "name": "prices.xlsx", "edited_by": "carol"}


def test_company_and_hours_keep_a_source_per_field():
    document = _save(COMPANY, {"name": "Acuven", "phone": "03-1", "addresses": ["A", "B"]}, username="alice")
    document[COMPANY]["sources"]["about"] = {"kind": "file", "name": "intro.docx", "paragraph": 2}
    document[COMPANY]["about"] = "We help."
    document = _save(COMPANY, {"name": "Acuven", "phone": "03-2", "about": "We help shops.",
                               "addresses": ["B", "A"]}, document, username="bob")
    assert document[COMPANY]["sources"] == {
        "name": {"kind": "typed", "by": "alice"},
        "phone": {"kind": "typed", "by": "bob"},
        "about": {"kind": "file", "name": "intro.docx", "paragraph": 2, "edited_by": "bob"},
        "addresses": {"kind": "typed", "by": "bob"}}
    document = _save(COMPANY, {"name": "Acuven", "addresses": ["B", "A"]}, document, username="carol")
    assert document[COMPANY]["sources"] == {"name": {"kind": "typed", "by": "alice"},
                                            "addresses": {"kind": "typed", "by": "bob"}}

    document = _save(HOURS, {"regular": "8am", "holidays": "Closed"}, document, username="alice")
    document = _save(HOURS, {"regular": "9am", "holidays": "Closed"}, document, username="bob")
    assert document[HOURS]["sources"] == {"regular": {"kind": "typed", "by": "bob"},
                                          "holidays": {"kind": "typed", "by": "alice"}}


# --- Restrictions -----------------------------------------------------------


def test_a_restriction_left_out_and_a_refused_one_differ():
    assert _refused(PRODUCTS, [{"name": "Kopi"}]) == [(doc.MISSING_FIELD, 1, "restricted")]
    assert _refused(PRODUCTS, [_product("Kopi"), _product("Marlboro", restricted="tobacco"),
                               _product("Amoxicillin", restricted="prescription")]) == [
        (doc.RESTRICTED_ITEM, 2, "restricted"), (doc.RESTRICTED_ITEM, 3, "restricted")]


def test_unrestricted_and_not_chosen_are_apart():
    document = _save(PRODUCTS, [_product("Kopi", restricted=value) for value in doc.RESTRICTED_VALUES])
    assert [p["restricted"] for p in document[PRODUCTS]] == [None, "health", "alcohol", "otc_medicine", "unset"]
    assert doc.unset_products(document[PRODUCTS]) == [document[PRODUCTS][4]["id"]]


# --- What the AI is given and its size --------------------------------------


def test_context_data_is_unfiltered_and_leaves_out_ids_sources_and_empties():
    document = _save(COMPANY, {"name": "Acuven", "addresses": ["Lot 1"]})
    document = _save(PRODUCTS, [_product("Susu", category="Baby", description="Good for bones", restricted="health"),
                                _product("Wine", restricted="alcohol"), _product("Cigar", restricted="unset")],
                     document)
    document = _save(VOICE, {"handover_topics": ["refund"]}, document)
    assert doc.context_data(document) == {
        "company": {"name": "Acuven", "addresses": ["Lot 1"]},
        "products": [{"name": "Susu", "category": "Baby", "description": "Good for bones", "no_health_claims": True},
                     {"name": "Wine"}, {"name": "Cigar"}],
        "always_hand_over": ["refund"],
        "never_mention": ["tobacco", "e-cigarettes and vapes", "prescription medicine", "alcohol",
                          "over-the-counter medicine"]}
    assert doc.context_data(doc.empty_document()) == {"never_mention": doc.context_data(document)["never_mention"]}


def test_context_data_names_every_part():
    document = _save(COMPANY, {"name": "A", "about": "B", "phone": "1", "email": "e", "website": "w"})
    document = _save(HOURS, {"regular": "8am", "holidays": "Closed"}, document)
    document = _save(FAQ, [{"question": "q", "answer": "a"}], document, make_id=_ids(10))
    document = _save(POLICIES, [{"title": "t", "text": "x"}], document, make_id=_ids(20))
    document = _save(VOICE, {"name": "Amin"}, document)
    data = doc.context_data(document)
    assert list(data) == ["assistant_name", "company", "opening_hours", "faq", "policies", "never_mention"]
    assert data["opening_hours"] == {"regular": "8am", "public_holidays": "Closed"}
    assert data["faq"] == [{"question": "q", "answer": "a"}]
    assert data["policies"] == [{"title": "t", "text": "x"}]
    assert data["assistant_name"] == "Amin"


def test_size_is_the_utf8_bytes_of_the_dumped_context():
    document = _save(PRODUCTS, [_product("咖啡 😋", description="Sedap")])
    expected = len(json.dumps(doc.context_data(document), ensure_ascii=False).encode("utf-8"))
    assert doc.size_bytes(document) == expected
    longer = _save(PRODUCTS, [_product("咖啡 😋 咖", description="Sedap")])
    assert doc.size_bytes(longer) == expected + 4


def test_ids_and_sources_are_not_counted():
    document = _with_file_products()
    size = doc.size_bytes(document)
    for product in document[PRODUCTS]:
        product["id"] = "f" * 12
        product["source"] = {"kind": "file", "name": "x" * 255, "page": 999, "edited_by": "someone"}
    document[COMPANY]["sources"] = {"name": {"kind": "typed", "by": "a" * 32}}
    assert doc.size_bytes(document) == size


def _sized(target):
    """A document whose size is exactly `target` bytes."""
    numbers = itertools.count(1)

    def product(description):
        return {"id": f"{next(numbers):012x}", "name": "p", "category": "", "price": "", "description": description,
                "restricted": None, "source": {"kind": "typed", "by": "alice"}}

    document = doc.empty_document()
    full = []
    while True:
        document[PRODUCTS] = full + [product("x")]
        need = target - doc.size_bytes(document)
        assert need >= 0
        if need < 1000:
            document[PRODUCTS][-1]["description"] = "x" * (1 + need)
            assert doc.size_bytes(document) == target
            return document
        full.append(product("x" * 500))


def test_the_publish_limit_to_the_byte():
    assert doc.PUBLISH_LIMIT_BYTES == 120 * 1024
    assert not doc.too_large_to_publish(_sized(doc.PUBLISH_LIMIT_BYTES))
    assert doc.too_large_to_publish(_sized(doc.PUBLISH_LIMIT_BYTES + 1))
    assert not doc.too_large_to_save(_sized(doc.PUBLISH_LIMIT_BYTES + 1))


def test_the_draft_limit_to_the_byte():
    assert doc.DRAFT_LIMIT_BYTES == 200 * 1024
    assert not doc.too_large_to_save(_sized(doc.DRAFT_LIMIT_BYTES))
    assert doc.too_large_to_save(_sized(doc.DRAFT_LIMIT_BYTES + 1))


# --- Differences ------------------------------------------------------------


def test_diff_finds_added_removed_and_changed():
    before = _save(PRODUCTS, [_product("A"), _product("B"), _product("C")])
    a, b, c = (p["id"] for p in before[PRODUCTS])
    after = _save(PRODUCTS, [_product("A", id=a, price="RM 5"), _product("C", id=c), _product("D")], before,
                  make_id=_ids(100))
    d = after[PRODUCTS][2]["id"]
    assert doc.diff(before, after) == {PRODUCTS: {"added": [d], "removed": [b], "changed": [a]}}
    assert doc.diff(after, before) == {PRODUCTS: {"added": [b], "removed": [d], "changed": [a]}}


def test_diff_ignores_sources_order_and_ids():
    before = _save(FAQ, [{"question": "q1", "answer": "a1"}, {"question": "q2", "answer": "a2"}])
    first, second = before[FAQ]
    # Other sources, the other order, and the first under another id.
    after = copy.deepcopy(before)
    after[FAQ] = [{**second, "source": {"kind": "typed", "by": "bob"}},
                  {**first, "id": "0000000000ff", "source": {"kind": "file", "name": "faq.docx", "paragraph": 1}}]
    after[COMPANY]["sources"] = {"name": {"kind": "typed", "by": "bob"}}
    assert doc.diff(before, after) == {}


def test_diff_cancels_only_one_for_one():
    before = _save(POLICIES, [{"title": "t", "text": "x"}])
    after = _save(POLICIES, [{"title": "t", "text": "x"}, {"title": "t", "text": "x"}], before, make_id=_ids(100))
    assert doc.diff(before, after) == {POLICIES: {"added": ["000000000065"], "removed": [], "changed": []}}


def test_diff_compares_the_other_sections_field_by_field():
    before = _save(COMPANY, {"name": "Acuven", "addresses": ["A", "B"]})
    after = _save(COMPANY, {"name": "Acuven Sdn Bhd", "addresses": ["B", "A"]}, before)
    after = _save(VOICE, {"tone": "professional"}, after)
    after = _save(HOURS, {"holidays": "Closed"}, after)
    assert doc.diff(before, after) == {COMPANY: {"changed": ["name", "addresses"]},
                                       HOURS: {"changed": ["holidays"]}, VOICE: {"changed": ["tone"]}}
    assert doc.diff(before, _save(COMPANY, {"name": "Acuven", "addresses": ["A", "B"]}, before, username="bob")) == {}


# --- Names that look restricted ---------------------------------------------

ALL_WORDS = [(kind, word) for kind, words in doc.RESTRICTED_WORDS.items() for word in words]


@pytest.mark.parametrize("kind, word", ALL_WORDS)
def test_every_listed_word_is_recognised(kind, word):
    assert kind in doc.name_kinds(word)
    assert kind in doc.name_kinds(f"Best {word.upper()} 330ml")
    assert kind in doc.name_kinds(f"特价{word}一瓶")


@pytest.mark.parametrize("name, kinds", [
    ("beer330ml", {doc.LIQUOR}),
    ("ＢＥＥＲ", {doc.LIQUOR}),
    ("Hua   Diao 花雕", {doc.LIQUOR}),
    ("Eye  drops 10ml", {doc.MEDICINE}),
    ("药材酒", {doc.LIQUOR}),
    ("药酒", {doc.LIQUOR, doc.MEDICINE}),
    ("燕窝酒", {doc.LIQUOR, doc.HEALTH_PRODUCT}),
    ("药材鸡汤", set()),
    ("药膳排骨", set()),
    ("Ginger tea", set()),
    ("Gingerbread", set()),
    ("Drumstick", set()),
    ("Birthday cake", set()),
    ("Kopi O", set()),
])
def test_names_are_read_as_whole_words(name, kinds):
    assert doc.name_kinds(name) == kinds


@pytest.mark.parametrize("name, restricted, ask", [
    ("药酒", "alcohol", False),
    ("药酒", "otc_medicine", False),
    ("药酒", "health", True),
    ("药酒", None, True),
    ("燕窝酒", "health", True),
    ("燕窝酒", "alcohol", False),
    ("燕窝", "health", False),
    ("燕窝", None, True),
    ("燕窝", "alcohol", True),
    ("Panadol", "otc_medicine", False),
    ("Panadol", "alcohol", True),
    ("Heineken", "alcohol", False),
    ("电子烟", None, True),
    ("电子烟", "alcohol", True),
    ("Rokok", "unset", True),
    ("Kopi O", None, False),
])
def test_only_the_strictest_tier_found_counts(name, restricted, ask):
    assert doc.should_ask(restricted, doc.name_kinds(name)) is ask


def test_the_fingerprint():
    product = {"name": "燕窝酒", "category": "Drinks", "price": "RM 88", "description": "😋", "restricted": "health"}
    expected = hashlib.sha256('["燕窝酒","Drinks","😋","health"]'.encode("utf-8")).hexdigest()
    assert doc.fingerprint(product) == expected


def test_seen_holds_until_name_category_description_or_restriction_change():
    document = _save(PRODUCTS, [_product("燕窝酒", restricted="health"), _product("Kopi")])
    product = document[PRODUCTS][0]
    assert doc.unseen_suspects(document[PRODUCTS], {}) == [product["id"]]
    seen = {product["id"]: doc.fingerprint(product)}
    assert doc.unseen_suspects(document[PRODUCTS], seen) == []
    assert doc.unseen_suspects([{**product, "price": "RM 99"}], seen) == []
    for change in ({"name": "燕窝酒 大"}, {"category": "Tonic"}, {"description": "Sihat"}, {"restricted": None}):
        assert doc.unseen_suspects([{**product, **change}], seen) == [product["id"]]


def test_kinds_found_elsewhere_are_added():
    document = _save(PRODUCTS, [_product("Loratadine 10mg")])
    product_id = document[PRODUCTS][0]["id"]
    assert doc.unseen_suspects(document[PRODUCTS], {}) == []
    assert doc.unseen_suspects(document[PRODUCTS], {}, {product_id: [doc.MEDICINE]}) == [product_id]
