"""Checking a capability pack's answer before it goes to the model (CHAT-TASK-199).

DESIGN_CAPABILITY_PACKS.md 4 and SUPPORT_CONTRACT_V1.md 12.4 to 12.6. Pure: no
database, no network, no clock; nothing calls this yet.

`check_answer` takes a role and the `data` of an `ok` answer and gives a
`Checked`: the answer with only the fields the contract names, or a problem.
Fields more are not wrong and are dropped; a field missing or of the wrong
form makes the whole answer a problem, so the caller says "cannot look it up
now" and gives the model none of it. A problem names a place and a rule, never
a value; the place holds the contract's field names and indexes counted from 0.

An order or a refund that is not there is not a problem: for the orders and
refunds roles an empty answer (`None` or `{}`) is a good "none", and so is a
page with no orders. A catalog page with no items still has `suggestions`.
What is done with `restricted` (SUPPORT_CONTRACT_V1.md 12.5) is not done here:
the field must be there, and its value is kept as it came.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date

# The roles answered here; `refunds.request` answers a `pending_id`, see `valid_ref`.
CATALOG_BROWSE = "catalog.browse"
CATALOG_SEARCH = "catalog.search"
CATALOG_ITEM = "catalog.item"
ORDERS_LIST = "orders.list"
ORDERS_STATUS = "orders.status"
REFUNDS_STATUS = "refunds.status"

PAGE_SIZE = 10
MAX_SUGGESTIONS = 5
NAME_CHARS = 200
DESCRIPTION_CHARS = 500
OFFER_CHARS = 100
TEXT_CHARS = 200
RESTRICTED_CHARS = 50

LANGUAGES = ("en", "zh", "ms")
TAX = frozenset({"included", "excluded", "none"})
STOCK = frozenset({"in", "low", "out", "bookable"})
ORDER_STATUS = frozenset({"pending_payment", "preparing", "partly_shipped", "shipped", "completed", "cancelled"})
REFUND_STATUS = frozenset({"submitted", "approved", "rejected", "expired"})

_REF = re.compile(r"[A-Za-z0-9._:\-]{1,100}")
_AMOUNT = re.compile(r"[0-9]{1,15}(\.[0-9]{1,4})?")
_CURRENCY = re.compile(r"[A-Z]{3}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


@dataclass(frozen=True)
class Checked:
    """The answer cut to the contract's fields, or why it is not one; `data` is None for "none" and for a problem."""

    data: dict | None = None
    problem: str | None = None

    @property
    def ok(self) -> bool:
        return self.problem is None


class _Bad(Exception):
    def __init__(self, place: str, rule: str) -> None:
        super().__init__(f"{place}: {rule}")


def valid_ref(value: object) -> bool:
    """A `ref`, which a `refunds.request`'s `pending_id` also is: 1 to 100 letters, digits and `._:-`."""
    return isinstance(value, str) and _REF.fullmatch(value) is not None


def check_answer(role: str, data: object) -> Checked:
    """The answer with only the contract's fields, or a problem. Never raises."""
    try:
        if role in (ORDERS_LIST, ORDERS_STATUS, REFUNDS_STATUS) and (data is None or data == {}):
            return Checked()
        if role == CATALOG_BROWSE:
            kind = data.get("kind") if isinstance(data, dict) else None
            if kind == "categories":
                return Checked(_categories(data))
            if kind == "products":
                return Checked(_products(data))
            raise _Bad("answer.kind", "is not categories or products")
        if role == CATALOG_SEARCH:
            if not isinstance(data, dict) or data.get("kind") != "products":
                raise _Bad("answer.kind", "is not products")
            return Checked(_products(data))
        if role == CATALOG_ITEM:
            return Checked(_item(data, "answer"))
        if role == ORDERS_LIST:
            return Checked(_page(data, "answer", _order))
        if role == ORDERS_STATUS:
            return Checked(_order_detail(data, "answer"))
        if role == REFUNDS_STATUS:
            return Checked(_refund(data, "answer"))
        return Checked(problem="role: is not one answered here")
    except _Bad as bad:
        return Checked(problem=str(bad))


# -- the common rules --------------------------------------------------------------


def _object(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise _Bad(where, "is not an object")
    return value


def _field(data: dict, key: str, where: str) -> object:
    if key not in data:
        raise _Bad(f"{where}.{key}", "is missing")
    return data[key]


def _list(value: object, where: str) -> list:
    if not isinstance(value, list):
        raise _Bad(where, "is not an array")
    return value


def _count(value: object, where: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise _Bad(where, "is not a whole number from 0")
    return value


def _ref(value: object, where: str) -> str:
    if not valid_ref(value):
        raise _Bad(where, "is not 1 to 100 letters, digits or . _ : -")
    return value


def _line(value: object, where: str, limit: int) -> str:
    if not isinstance(value, str) or not value:
        raise _Bad(where, "is not text")
    if len(value) > limit:
        raise _Bad(where, f"is longer than {limit} characters")
    if value.splitlines() != [value]:
        raise _Bad(where, "is more than one line")
    return value


def _optional_line(data: dict, key: str, where: str, limit: int) -> str | None:
    value = data.get(key)
    return None if value is None else _line(value, f"{where}.{key}", limit)


def _name(value: object, where: str) -> dict:
    name = _object(value, where)
    if "en" not in name:
        raise _Bad(f"{where}.en", "is missing")
    return {language: _line(name[language], f"{where}.{language}", NAME_CHARS)
            for language in LANGUAGES if language in name}


def _money(value: object, where: str) -> dict:
    money = _object(value, where)
    amount = _field(money, "amount", where)
    if not isinstance(amount, str) or _AMOUNT.fullmatch(amount) is None:
        raise _Bad(f"{where}.amount", "is not a decimal written as text")
    currency = _field(money, "currency", where)
    if not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None:
        raise _Bad(f"{where}.currency", "is not a three-letter currency code")
    return {"amount": amount, "currency": currency}


def _date(value: object, where: str) -> str:
    if isinstance(value, str) and _DATE.fullmatch(value) is not None:
        try:
            date.fromisoformat(value)
            return value
        except ValueError:
            pass
    raise _Bad(where, "is not a date YYYY-MM-DD")


def _optional_date(data: dict, key: str, where: str) -> str | None:
    value = _field(data, key, where)
    return None if value is None else _date(value, f"{where}.{key}")


def _one_of(value: object, allowed: frozenset[str], where: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise _Bad(where, "is not one of the allowed values")
    return value


def _page(data: object, where: str, check_item) -> dict:
    """`total`, `page`, `pages` and at most ten `items` that agree with them; the items checked one by one."""
    data = _object(data, where)
    total = _count(_field(data, "total", where), f"{where}.total")
    page = _count(_field(data, "page", where), f"{where}.page")
    pages = _count(_field(data, "pages", where), f"{where}.pages")
    items = _list(_field(data, "items", where), f"{where}.items")
    if len(items) > PAGE_SIZE:
        raise _Bad(f"{where}.items", f"has more than {PAGE_SIZE} items")
    if page < 1:
        raise _Bad(f"{where}.page", "is less than 1")
    if total == 0:
        if pages > 1:
            raise _Bad(f"{where}.pages", "does not agree with total")
        if page != 1:
            raise _Bad(f"{where}.page", "is past pages")
    else:
        if pages != -(-total // PAGE_SIZE):
            raise _Bad(f"{where}.pages", "does not agree with total")
        if page > pages:
            raise _Bad(f"{where}.page", "is past pages")
    if len(items) != min(PAGE_SIZE, max(total - PAGE_SIZE * (page - 1), 0)):
        raise _Bad(f"{where}.total", "does not agree with the items on the page")
    return {"total": total, "page": page, "pages": pages,
            "items": [check_item(item, f"{where}.items[{index}]") for index, item in enumerate(items)]}


# -- the catalog pack --------------------------------------------------------------


def _category(value: object, where: str, children: bool) -> dict:
    data = _object(value, where)
    category = {"ref": _ref(_field(data, "ref", where), f"{where}.ref"),
                "name": _name(_field(data, "name", where), f"{where}.name"),
                "available_items": _count(_field(data, "available_items", where), f"{where}.available_items")}
    if data.get("restricted") is not None:
        category["restricted"] = _line(data["restricted"], f"{where}.restricted", RESTRICTED_CHARS)
    if children:
        # The next level down only; a third level's `children` is a field more, and dropped.
        below = _list(_field(data, "children", where), f"{where}.children")
        category["children"] = [_category(child, f"{where}.children[{index}]", children=False)
                                for index, child in enumerate(below)]
    return category


def _categories(data: dict) -> dict:
    uncategorised = _count(_field(data, "uncategorised", "answer"), "answer.uncategorised")
    page = _page(data, "answer", lambda item, where: _category(item, where, children=True))
    return {"kind": "categories", "uncategorised": uncategorised, **page}


def _suggestions(data: dict) -> list:
    suggestions = _list(_field(data, "suggestions", "answer"), "answer.suggestions")
    if len(suggestions) > MAX_SUGGESTIONS:
        raise _Bad("answer.suggestions", f"has more than {MAX_SUGGESTIONS} items")
    return [_category(suggestion, f"answer.suggestions[{index}]", children=False)
            for index, suggestion in enumerate(suggestions)]


def _products(data: dict) -> dict:
    page = _page(data, "answer", _product)
    return {"kind": "products", **page, "suggestions": _suggestions(data)}


def _price(value: object, where: str) -> dict:
    data = _object(value, where)
    if "from" in data or "to" in data:
        return {"from": _money(_field(data, "from", where), f"{where}.from"),
                "to": _money(_field(data, "to", where), f"{where}.to")}
    return _money(data, where)


def _stock(data: dict, where: str) -> dict:
    stock = _one_of(_field(data, "stock", where), STOCK, f"{where}.stock")
    held = {"stock": stock}
    if data.get("quantity") is not None:
        if stock == "bookable":
            raise _Bad(f"{where}.quantity", "is given for bookable")
        held["quantity"] = _count(data["quantity"], f"{where}.quantity")
    return held


def _product(value: object, where: str) -> dict:
    data = _object(value, where)
    product = {"ref": _ref(_field(data, "ref", where), f"{where}.ref"),
               "name": _name(_field(data, "name", where), f"{where}.name"),
               "price": _price(_field(data, "price", where), f"{where}.price"),
               "tax": _one_of(_field(data, "tax", where), TAX, f"{where}.tax"),
               **_stock(data, where)}
    restricted = _field(data, "restricted", where)
    product["restricted"] = None if restricted is None else _line(restricted, f"{where}.restricted",
                                                                  RESTRICTED_CHARS)
    offer = _optional_line(data, "offer", where, OFFER_CHARS)
    if offer is not None:
        product["offer"] = offer
    return product


def _variant(value: object, where: str) -> dict:
    data = _object(value, where)
    return {"ref": _ref(_field(data, "ref", where), f"{where}.ref"),
            "name": _name(_field(data, "name", where), f"{where}.name"),
            "price": _money(_field(data, "price", where), f"{where}.price"),
            **_stock(data, where)}


def _item(value: object, where: str) -> dict:
    data = _object(value, where)
    item = _product(data, where)
    description = data.get("description")
    if description is not None:
        if not isinstance(description, str):
            raise _Bad(f"{where}.description", "is not text")
        if len(description) > DESCRIPTION_CHARS:
            raise _Bad(f"{where}.description", f"is longer than {DESCRIPTION_CHARS} characters")
        item["description"] = description
    variants = _list(_field(data, "variants", where), f"{where}.variants")
    item["variants"] = [_variant(variant, f"{where}.variants[{index}]") for index, variant in enumerate(variants)]
    return item


# -- the orders and refunds packs --------------------------------------------------


def _refund(value: object, where: str) -> dict:
    data = _object(value, where)
    return {"ref": _ref(_field(data, "ref", where), f"{where}.ref"),
            "order": _ref(_field(data, "order", where), f"{where}.order"),
            "status": _one_of(_field(data, "status", where), REFUND_STATUS, f"{where}.status"),
            "amount": _money(_field(data, "amount", where), f"{where}.amount"),
            "submitted_on": _date(_field(data, "submitted_on", where), f"{where}.submitted_on")}


def _order(value: object, where: str) -> dict:
    data = _object(value, where)
    return {"ref": _ref(_field(data, "ref", where), f"{where}.ref"),
            "ordered_on": _date(_field(data, "ordered_on", where), f"{where}.ordered_on"),
            "status": _one_of(_field(data, "status", where), ORDER_STATUS, f"{where}.status"),
            "total": _money(_field(data, "total", where), f"{where}.total")}


def _quantity(value: object, where: str) -> int | float:
    # An ERP may sell by weight, so a quantity need not be whole.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Bad(where, "is not a number above 0")
    if (isinstance(value, float) and not math.isfinite(value)) or value <= 0:
        raise _Bad(where, "is not a number above 0")
    return value


def _order_line(value: object, where: str) -> dict:
    data = _object(value, where)
    item = _field(data, "item", where)
    return {"ref": _ref(_field(data, "ref", where), f"{where}.ref"),
            "item": None if item is None else _ref(item, f"{where}.item"),
            "name": _name(_field(data, "name", where), f"{where}.name"),
            "quantity": _quantity(_field(data, "quantity", where), f"{where}.quantity"),
            "amount": _money(_field(data, "amount", where), f"{where}.amount")}


def _order_detail(value: object, where: str) -> dict:
    data = _object(value, where)
    order = _order(data, where)
    lines = _list(_field(data, "lines", where), f"{where}.lines")
    refunds = _list(_field(data, "refunds", where), f"{where}.refunds")
    _field(data, "carrier", where)
    _field(data, "tracking", where)
    return {**order,
            "lines": [_order_line(line, f"{where}.lines[{index}]") for index, line in enumerate(lines)],
            "refunded": _money(_field(data, "refunded", where), f"{where}.refunded"),
            "refunds": [_refund(refund, f"{where}.refunds[{index}]") for index, refund in enumerate(refunds)],
            "shipped_on": _optional_date(data, "shipped_on", where),
            "carrier": _optional_line(data, "carrier", where, TEXT_CHARS),
            "tracking": _optional_line(data, "tracking", where, TEXT_CHARS),
            "delivered_on": _optional_date(data, "delivered_on", where)}
