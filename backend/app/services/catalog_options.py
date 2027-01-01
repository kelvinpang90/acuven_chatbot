"""The options a catalog answer leaves behind the reply, and the sentence a tap turns into (CHAT-TASK-242).

DESIGN_CAPABILITY_PACKS.md 5 and 14.3. `offer` takes an answer already checked
by `integrations.answers` (and with the restricted goods taken out), withdraws
every list queued this turn -- the old ERP tools' too -- and queues one built
from it, when the outbox is open and there are two rows or more. `choices_for`
is the pure half of that. `tapped` is the other direction: a row id and the
title WhatsApp sent back, as the sentence the customer is taken to have said,
or None for a row that is not one of ours.

Nothing calls this yet.
"""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

from app.integrations import answers
from app.services import outbox, whatsapp

CATEGORY_ROW_PREFIX = "catalog:category:"
ITEM_ROW_PREFIX = "catalog:item:"

ROLES = frozenset({answers.CATALOG_BROWSE, answers.CATALOG_SEARCH, answers.CATALOG_ITEM})

EN, ZH, MS = "en", "zh", "ms"

# 14.3, word for word; approved by Kelvin 2027-01-01.
WORDS = {
    ZH: {
        "categories": "看分类",
        "categories_body": "点一个分类，看里面有什么。",
        "products": "看商品",
        "products_body": "点一个商品，看价钱和库存。",
        "page": "第 {page} 页，共 {pages} 页。",
        "more": "回复「还有吗」看下一页。",
        "count": "{n} 款",
        "count_one": "{n} 款",
        "in_n": "有货 {n}",
        "in": "有货",
        "low_n": "只剩 {n}",
        "low": "快卖完",
        "out": "缺货",
        "bookable": "可预订",
        "excluded": "未含税",
    },
    EN: {
        "categories": "View categories",
        "categories_body": "Tap a category to see what is in it.",
        "products": "View products",
        "products_body": "Tap a product to see its price and stock.",
        "page": "Page {page} of {pages}.",
        "more": 'Reply "more" for the next page.',
        "count": "{n} products",
        "count_one": "{n} product",
        "in_n": "{n} in stock",
        "in": "In stock",
        "low_n": "Only {n} left",
        "low": "Low stock",
        "out": "Out of stock",
        "bookable": "Can be booked",
        "excluded": "before tax",
    },
    MS: {
        "categories": "Lihat kategori",
        "categories_body": "Tekan satu kategori untuk melihat isinya.",
        "products": "Lihat produk",
        "products_body": "Tekan satu produk untuk melihat harga dan stoknya.",
        "page": "Halaman {page} daripada {pages}.",
        "more": 'Balas "lagi" untuk halaman seterusnya.',
        "count": "{n} produk",
        "count_one": "{n} produk",
        "in_n": "{n} dalam stok",
        "in": "Ada stok",
        "low_n": "Tinggal {n}",
        "low": "Stok hampir habis",
        "out": "Stok habis",
        "bookable": "Boleh ditempah",
        "excluded": "belum termasuk cukai",
    },
}

SEPARATOR = " · "

CATEGORY_SENTENCE = "Show me the products in the category {name} (ref {ref})."
ITEM_SENTENCE = "Tell me about the product {name} (ref {ref})."

# Line breaks and tabs become a space; what cannot be seen at all goes.
_BREAKS = frozenset({"Cc", "Zl", "Zp"})
_UNSEEN = frozenset({"Cf", "Cs", "Co", "Cn"})
_SPACES = re.compile(r"\s+")


def language_of(value: object) -> str:
    """The conversation's language, or English for anything but the three."""
    return value if value in (EN, ZH, MS) else EN


def plain(text: object) -> str:
    """The other side's words as one line of plain text: no line breaks, nothing unseen."""
    if not isinstance(text, str):
        return ""
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if category in _BREAKS:
            kept.append(" ")
        elif category not in _UNSEEN:
            kept.append(char)
    return _SPACES.sub(" ", "".join(kept)).strip()


def offer(role: str, answer: dict | None, language: object = None) -> bool:
    """Withdraw every list queued, then queue the one this answer makes. Whether one was queued.

    Any answer of the catalog pack withdraws them: one item, nothing found, a
    list of one -- what the customer is choosing from has moved on. Another
    role touches nothing.
    """
    if role not in ROLES:
        return False
    outbox.withdraw_all_choices()
    if role == answers.CATALOG_ITEM or not outbox.available():
        return False
    choices = choices_for(answer, language)
    return choices is not None and outbox.add(choices)


def choices_for(answer: dict | None, language: object = None) -> outbox.Choices | None:
    """The list for a page of categories or products, or None when it would have fewer than two rows."""
    if not isinstance(answer, dict):
        return None
    words = WORDS[language_of(language)]
    if answer.get("kind") == "categories":
        rows = _category_rows(_categories_shown(answer.get("items") or []), language)
        return _choices(rows, words, "categories", _pages(answer, words))
    if answer.get("kind") == "products":
        items = answer.get("items") or []
        if items:
            rows = _rows(((item["ref"], item["name"], _product_line(item, words)) for item in items), language)
            return _choices(rows, words, "products", _pages(answer, words), ITEM_ROW_PREFIX)
        stocked = [suggestion for suggestion in answer.get("suggestions") or [] if suggestion["available_items"]]
        return _choices(_category_rows(stocked, language), words, "categories", [])
    return None


def tapped(row_id: object, title: object) -> str | None:
    """The sentence a tapped row stands for, or None when the row is not one of ours or its ref breaks the rules.

    The old ERP rows (`sku:`, `category:`) are not ours: they keep their own way.
    """
    if not isinstance(row_id, str):
        return None
    for prefix, sentence in ((CATEGORY_ROW_PREFIX, CATEGORY_SENTENCE), (ITEM_ROW_PREFIX, ITEM_SENTENCE)):
        if row_id.startswith(prefix):
            ref = row_id[len(prefix):]
            if not answers.valid_ref(ref):
                return None
            return sentence.format(name=plain(title) or ref, ref=ref)
    return None


# -- building the rows -------------------------------------------------------------


def _categories_shown(categories: list[dict]) -> list[dict]:
    """The top categories in stock; fewer than two of those, the ones in stock a level down."""
    stocked = [category for category in categories if category["available_items"]]
    if len(stocked) >= 2:
        return stocked
    return [child for category in stocked for child in category.get("children") or [] if child["available_items"]]


def _category_rows(categories: list[dict], language: object) -> list[tuple[str, str, str]]:
    words = WORDS[language_of(language)]
    return _rows(
        ((category["ref"], category["name"], _count(category["available_items"], words)) for category in categories),
        language,
    )


def _rows(entries, language: object = None) -> list[tuple[str, str, str]]:
    """(ref, name, second line) for each entry with a name, the first of each ref, at most a list's worth."""
    rows: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for ref, name, details in entries:
        called = _name(name, language)
        if not called or ref in seen:
            continue
        seen.add(ref)
        rows.append((ref, called, details))
        if len(rows) == whatsapp.MAX_LIST_ROWS:
            break
    return rows


def _name(name: dict, language: object) -> str:
    return plain(name.get(language_of(language))) or plain(name.get(EN))


def _choices(rows, words: dict, kind: str, pages: list[str],
             prefix: str = CATEGORY_ROW_PREFIX) -> outbox.Choices | None:
    if len(rows) < 2:
        return None
    joiner = "" if words is WORDS[ZH] else " "
    return outbox.Choices(
        body=joiner.join([words[f"{kind}_body"], *pages]),
        button=words[kind],
        section_title=words[kind],
        rows=[_row(f"{prefix}{ref}", name, details) for ref, name, details in rows],
    )


def _row(row_id: str, name: str, details: str) -> dict:
    """The name as the title; too long for it, the full name leads the second line, cut before the details are."""
    if len(name) <= whatsapp.MAX_ROW_TITLE_CHARS:
        return whatsapp.list_row(row_id, name, details)
    room = whatsapp.MAX_ROW_DESCRIPTION_CHARS - len(SEPARATOR) - len(details)
    if room < 2:
        return whatsapp.list_row(row_id, name, details)
    full = name if len(name) <= room else name[: room - 1].rstrip() + "…"
    return whatsapp.list_row(row_id, name, f"{full}{SEPARATOR}{details}")


def _pages(answer: dict, words: dict) -> list[str]:
    page, pages = answer.get("page") or 1, answer.get("pages") or 0
    if pages <= 1:
        return []
    said = [words["page"].format(page=page, pages=pages)]
    if page < pages:
        said.append(words["more"])
    return said


def _count(n: int, words: dict) -> str:
    return words["count_one" if n == 1 else "count"].format(n=n)


def _product_line(item: dict, words: dict) -> str:
    """Price, before tax when it is, and stock, in that order."""
    parts = [_price(item["price"])]
    if item.get("tax") == "excluded":
        parts.append(words["excluded"])
    parts.append(_stock(item, words))
    return SEPARATOR.join(parts)


def _price(price: dict) -> str:
    if "from" in price:
        return f"{_currency(price['from'])} {_amount(price['from'])}–{_amount(price['to'])}"
    return f"{_currency(price)} {_amount(price)}"


def _currency(money: dict) -> str:
    return "RM" if money["currency"] == "MYR" else money["currency"]


def _amount(money: dict) -> str:
    return f"{Decimal(money['amount']):.2f}"


def _stock(item: dict, words: dict) -> str:
    stock, quantity = item["stock"], item.get("quantity")
    if stock in ("in", "low") and quantity is not None:
        return words[f"{stock}_n"].format(n=quantity)
    return words[stock]
