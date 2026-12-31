"""Checking a capability pack's answer before it goes to the model (CHAT-TASK-199, CHAT-TASK-200, CHAT-TASK-208).

DESIGN_CAPABILITY_PACKS.md 4 and 13.2, DESIGN_MORE_PACKS.md 12.2,
SUPPORT_CONTRACT_V1.md 12.4 to 12.8. Pure: no database, no network, no clock;
nothing calls this yet.

`check_answer` takes a role, the `data` of an `ok` answer and the inputs sent,
and gives a `Checked`: the answer with only the fields the contract names, or a
problem. Fields more are not wrong and are dropped; a field missing or of the
wrong form makes the whole answer a problem, so the caller says "cannot look it
up now" and gives the model none of it. A problem names a place and a rule,
never a value; the place holds the contract's field names and indexes counted
from 0.

An order or a refund that is not there is not a problem: for the orders and
refunds roles an empty answer (`None` or `{}`) is a good "none", and so is a
page with no orders. A catalog page with no items still has `suggestions`.

`withhold_restricted` is the second step (SUPPORT_CONTRACT_V1.md 12.5): it takes
a checked answer and the restricted kinds the tenant opened, and gives the
answer without what cannot be sold in the chat, with counts of what was taken
out. The acceptance run looks at the answer before this step, never after.

A cart link (SUPPORT_CONTRACT_V1.md 12.8) is checked here too, but its `url` is
for the button only: `link_host_allowed` says whether the url's host is one the
operator registered, and `without_link` gives the share the model, the console
and the history get, with neither `url` nor `link` in it.
"""
from __future__ import annotations

import copy
import math
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

# The roles answered here; `refunds.request` answers a `pending_id`, see `valid_ref`.
CATALOG_BROWSE = "catalog.browse"
CATALOG_SEARCH = "catalog.search"
CATALOG_ITEM = "catalog.item"
ORDERS_LIST = "orders.list"
ORDERS_STATUS = "orders.status"
REFUNDS_STATUS = "refunds.status"
DELIVERY_QUOTE = "delivery.quote"
ORDERING_LINK = "ordering.link"

PAGE_SIZE = 10
MAX_SUGGESTIONS = 5
NAME_CHARS = 200
DESCRIPTION_CHARS = 500
OFFER_CHARS = 100
TEXT_CHARS = 200
RESTRICTED_CHARS = 50
MAX_OPTIONS = 5
URL_CHARS = 500

LANGUAGES = ("en", "zh", "ms")
TAX = frozenset({"included", "excluded", "none"})
STOCK = frozenset({"in", "low", "out", "bookable"})
ORDER_STATUS = frozenset({"pending_payment", "preparing", "partly_shipped", "shipped", "completed", "cancelled"})
REFUND_STATUS = frozenset({"submitted", "approved", "rejected", "expired"})
LINK_PROBLEMS = frozenset({"out_of_stock", "too_many", "unknown_item", "variant_needed", "wrong_variant",
                           "not_sold_here"})
# The five fields of a cart link that are all there with no problems and all null with some.
LINK_FIELDS = ("link", "url", "expires_at", "pay_within_minutes", "subtotal")

# SUPPORT_CONTRACT_V1.md 12.5: never sold in the chat; only these two may be opened; kept without its sales words.
FORBIDDEN = frozenset({"tobacco", "prescription"})
OPENABLE = frozenset({"alcohol", "otc_medicine"})
HEALTH = "health"

_REF = re.compile(r"[A-Za-z0-9._:\-]{1,100}")
_AMOUNT = re.compile(r"(0|[1-9][0-9]{0,11})(\.[0-9]{1,2})?")
_CURRENCY = re.compile(r"[A-Z]{3}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_MOMENT = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})Z")
_HOST = re.compile(r"[A-Za-z0-9.\-]+")


@dataclass(frozen=True)
class Checked:
    """The answer cut to the contract's fields, or why it is not one; `data` is None for "none" and for a problem."""

    data: dict | None = None
    problem: str | None = None

    @property
    def ok(self) -> bool:
        return self.problem is None


@dataclass(frozen=True)
class Withheld:
    """A checked answer without what is not sold here; `data` is None for one product taken out.

    `forbidden_seen` is whether `tobacco` or `prescription` was anywhere in the
    answer before anything was taken out, for the caller to raise an alert.
    """

    data: dict | None = None
    forbidden_seen: bool = False


class _Bad(Exception):
    def __init__(self, place: str, rule: str) -> None:
        super().__init__(f"{place}: {rule}")


def valid_ref(value: object) -> bool:
    """A `ref`, which a `refunds.request`'s `pending_id` also is: 1 to 100 letters, digits and `._:-`."""
    return isinstance(value, str) and _REF.fullmatch(value) is not None


def check_answer(role: str, data: object, inputs: object = None) -> Checked:
    """The answer with only the contract's fields, or a problem. Never raises.

    `inputs` are the inputs sent with the call; a `catalog.browse` with a
    `category` (not `None` nor empty) is answered with products, one without
    with categories. The `lines` sent count for `delivery.quote` (none sent,
    a free fee has no threshold) and `ordering.link` (none sent, its problems
    cannot be checked, so it is a problem itself).
    """
    try:
        if role in (ORDERS_LIST, ORDERS_STATUS, REFUNDS_STATUS) and (data is None or data == {}):
            return Checked()
        if role == CATALOG_BROWSE:
            kind = data.get("kind") if isinstance(data, dict) else None
            if kind not in ("categories", "products"):
                raise _Bad("answer.kind", "is not categories or products")
            if _has_category(inputs):
                if kind != "products":
                    raise _Bad("answer.kind", "is not products when a category is given")
                return Checked(_products(data))
            if kind != "categories":
                raise _Bad("answer.kind", "is not categories when no category is given")
            return Checked(_categories(data))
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
        if role == DELIVERY_QUOTE:
            return Checked(_delivery(data, _lines_sent(inputs)))
        if role == ORDERING_LINK:
            return Checked(_link(data, _lines_sent(inputs)))
        return Checked(problem="role: is not one answered here")
    except _Bad as bad:
        return Checked(problem=str(bad))


def _has_category(inputs: object) -> bool:
    return isinstance(inputs, dict) and inputs.get("category") not in (None, "")


def _lines_sent(inputs: object) -> list | None:
    """The `lines` sent, or None when there are none or one has no text `item` or no `quantity` from 1.

    How many lines and how many of each is not checked here; the caller sent them.
    """
    lines = inputs.get("lines") if isinstance(inputs, dict) else None
    if not isinstance(lines, list) or not lines:
        return None
    for line in lines:
        if not isinstance(line, dict) or not isinstance(line.get("item"), str) or not _from_one(line.get("quantity")):
            return None
    return lines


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


def _from_one(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _count_from_one(value: object, where: str) -> int:
    if not _from_one(value):
        raise _Bad(where, "is not a whole number from 1")
    return value


def _nullable_count(data: dict, key: str, where: str) -> int | None:
    value = _field(data, key, where)
    return None if value is None else _count(value, f"{where}.{key}")


def _boolean(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise _Bad(where, "is not true or false")
    return value


def _ref(value: object, where: str) -> str:
    if not valid_ref(value):
        raise _Bad(where, "is not 1 to 100 letters, digits or . _ : -")
    return value


def _blank(value: object) -> bool:
    return isinstance(value, str) and not value.strip()


def _clean(value: str, where: str, allowed: str = "") -> str:
    """No lone surrogate and no control character (Unicode `Cc`) but those `allowed`."""
    for char in value:
        if 0xD800 <= ord(char) <= 0xDFFF:
            raise _Bad(where, "has a lone surrogate")
        if unicodedata.category(char) == "Cc" and char not in allowed:
            raise _Bad(where, "has a control character")
    return value


def _line(value: object, where: str, limit: int) -> str:
    if not isinstance(value, str) or not value:
        raise _Bad(where, "is not text")
    if len(value) > limit:
        raise _Bad(where, f"is longer than {limit} characters")
    if value.splitlines() != [value]:
        raise _Bad(where, "is more than one line")
    return _clean(value, where)


def _optional_line(data: dict, key: str, where: str, limit: int) -> str | None:
    # A field left empty is often sent as empty text, so blank is the same as not given.
    value = data.get(key)
    return None if value is None or _blank(value) else _line(value, f"{where}.{key}", limit)


def _name(value: object, where: str) -> dict:
    name = _object(value, where)
    en = _line(_field(name, "en", where), f"{where}.en", NAME_CHARS)
    if not en.strip():
        raise _Bad(f"{where}.en", "is blank")
    kept = {"en": en}
    for language in LANGUAGES[1:]:
        text = _optional_line(name, language, where, NAME_CHARS)
        if text is not None:
            kept[language] = text
    return kept


def _money(value: object, where: str) -> dict:
    money = _object(value, where)
    amount = _field(money, "amount", where)
    if not isinstance(amount, str) or _AMOUNT.fullmatch(amount) is None:
        raise _Bad(f"{where}.amount", "is not a decimal written as text")
    currency = _field(money, "currency", where)
    if not isinstance(currency, str) or _CURRENCY.fullmatch(currency) is None:
        raise _Bad(f"{where}.currency", "is not a three-letter currency code")
    return {"amount": amount, "currency": currency}


def _nullable_money(data: dict, key: str, where: str) -> dict | None:
    value = _field(data, key, where)
    return None if value is None else _money(value, f"{where}.{key}")


def _same_money(one: dict, other: dict) -> bool:
    # By value: "12.9" is "12.90"; another currency is another price.
    return one["currency"] == other["currency"] and Decimal(one["amount"]) == Decimal(other["amount"])


def _date(value: object, where: str) -> str:
    if isinstance(value, str) and _DATE.fullmatch(value) is not None:
        try:
            date.fromisoformat(value)
            return value
        except ValueError:
            pass
    raise _Bad(where, "is not a date YYYY-MM-DD")


def _optional_date(data: dict, key: str, where: str) -> str | None:
    value = data.get(key)
    return None if value is None else _date(value, f"{where}.{key}")


def _one_of(value: object, allowed: frozenset[str], where: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise _Bad(where, "is not one of the allowed values")
    return value


def _page(data: object, where: str, check_item) -> dict:
    """`total`, `page`, `pages` and at most ten `items` that agree with them; the items checked one by one.

    A page may hold fewer than ten with more after it, and a page past the
    last is empty; a page up to the last of a `total` above 0 is not. Ten to a
    page, `pages` is never fewer than `total` needs; each page before the last
    holds at least one, so the last holds no more than is left after them.
    The last is not held to a floor: the contract 12.5 examples, which must
    pass as written, show one item on page 1 of 1 of a `total` of 5 and of 8.
    """
    data = _object(data, where)
    total = _count(_field(data, "total", where), f"{where}.total")
    page = _count(_field(data, "page", where), f"{where}.page")
    pages = _count(_field(data, "pages", where), f"{where}.pages")
    items = _list(_field(data, "items", where), f"{where}.items")
    if len(items) > PAGE_SIZE:
        raise _Bad(f"{where}.items", f"has more than {PAGE_SIZE} items")
    if page < 1:
        raise _Bad(f"{where}.page", "is less than 1")
    if len(items) > total:
        raise _Bad(f"{where}.total", "does not agree with the items on the page")
    if (total == 0 and pages > 1) or pages < -(-total // PAGE_SIZE):
        raise _Bad(f"{where}.pages", "does not agree with total")
    if page > pages:
        if items:
            raise _Bad(f"{where}.page", "is past pages")
    elif (total > 0 and not items) or (page == pages and len(items) > total - (page - 1)):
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
        low = _money(_field(data, "from", where), f"{where}.from")
        high = _money(_field(data, "to", where), f"{where}.to")
        if high["currency"] != low["currency"]:
            raise _Bad(f"{where}.to.currency", "is not the currency of from")
        if Decimal(low["amount"]) > Decimal(high["amount"]):
            raise _Bad(f"{where}.from", "is more than to")
        return {"from": low, "to": high}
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
    if description is not None and not _blank(description):
        if not isinstance(description, str):
            raise _Bad(f"{where}.description", "is not text")
        if len(description) > DESCRIPTION_CHARS:
            raise _Bad(f"{where}.description", f"is longer than {DESCRIPTION_CHARS} characters")
        item["description"] = _clean(description, f"{where}.description", allowed="\n\r\t")
    variants = _list(_field(data, "variants", where), f"{where}.variants")
    item["variants"] = [_variant(variant, f"{where}.variants[{index}]") for index, variant in enumerate(variants)]
    if "amount" in item["price"]:
        # One price is every variant's price; a variant sold out is not compared, it may be an old price.
        for index, variant in enumerate(item["variants"]):
            if variant["stock"] != "out" and not _same_money(variant["price"], item["price"]):
                raise _Bad(f"{where}.variants[{index}].price", "is not the item's price")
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
    refunds = [_refund(refund, f"{where}.refunds[{index}]")
               for index, refund in enumerate(_list(_field(data, "refunds", where), f"{where}.refunds"))]
    for index, refund in enumerate(refunds):
        if refund["order"] != order["ref"]:
            raise _Bad(f"{where}.refunds[{index}].order", "is not this order")
    return {**order,
            "lines": [_order_line(line, f"{where}.lines[{index}]") for index, line in enumerate(lines)],
            "refunded": _money(_field(data, "refunded", where), f"{where}.refunded"),
            "refunds": refunds,
            "shipped_on": _optional_date(data, "shipped_on", where),
            "carrier": _optional_line(data, "carrier", where, TEXT_CHARS),
            "tracking": _optional_line(data, "tracking", where, TEXT_CHARS),
            "delivered_on": _optional_date(data, "delivered_on", where)}


# -- the delivery pack (SUPPORT_CONTRACT_V1.md 12.7) --------------------------------


def _delivery(value: object, lines: list | None) -> dict:
    data = _object(value, "answer")
    delivers = _boolean(_field(data, "delivers", "answer"), "answer.delivers")
    pickup = _boolean(_field(data, "pickup", "answer"), "answer.pickup")
    options = _list(_field(data, "options", "answer"), "answer.options")
    if len(options) > MAX_OPTIONS:
        raise _Bad("answer.options", f"has more than {MAX_OPTIONS} items")
    # Empty for "not delivered there" only, so it cannot be read as an error.
    if delivers and not options:
        raise _Bad("answer.options", "is empty when delivers is true")
    if not delivers and options:
        raise _Bad("answer.options", "is not empty when delivers is false")
    kept = [_option(option, f"answer.options[{index}]", lines) for index, option in enumerate(options)]
    refs = set()
    for index, option in enumerate(kept):
        if option["ref"] in refs:
            raise _Bad(f"answer.options[{index}].ref", "is the ref of an earlier option")
        refs.add(option["ref"])
    return {"delivers": delivers, "pickup": pickup, "options": kept}


def _option(value: object, where: str, lines: list | None) -> dict:
    data = _object(value, where)
    option = {"ref": _ref(_field(data, "ref", where), f"{where}.ref"),
              "name": _name(_field(data, "name", where), f"{where}.name"),
              "fee": _nullable_money(data, "fee", where),
              "free_from": _nullable_money(data, "free_from", where),
              "estimated_days_min": _nullable_count(data, "estimated_days_min", where),
              "estimated_days_max": _nullable_count(data, "estimated_days_max", where)}
    fee, free_from = option["fee"], option["free_from"]
    if fee is not None and free_from is not None and fee["currency"] != free_from["currency"]:
        raise _Bad(f"{where}.free_from.currency", "is not the currency of fee")
    # Asked without lines, a free fee is always free, so there is no threshold.
    if lines is None and fee is not None and Decimal(fee["amount"]) == 0 and free_from is not None:
        raise _Bad(f"{where}.free_from", "is not null when fee is 0 and no lines were sent")
    low, high = option["estimated_days_min"], option["estimated_days_max"]
    if (low is None) != (high is None):
        raise _Bad(f"{where}.estimated_days_min", "and estimated_days_max are not both given or both null")
    if low is not None and low > high:
        raise _Bad(f"{where}.estimated_days_min", "is more than estimated_days_max")
    return option


# -- the ordering pack (SUPPORT_CONTRACT_V1.md 12.8) --------------------------------


def _link(value: object, lines: list | None) -> dict:
    if lines is None:
        raise _Bad("inputs.lines", "are not given, so the lines of the problems cannot be checked")
    data = _object(value, "answer")
    fields = {key: _field(data, key, "answer") for key in LINK_FIELDS}
    problems = _list(_field(data, "problems", "answer"), "answer.problems")
    kept = [_link_problem(problem, f"answer.problems[{index}]", lines) for index, problem in enumerate(problems)]
    seen = set()
    for index, problem in enumerate(kept):
        if problem["line"] in seen:
            raise _Bad(f"answer.problems[{index}].line", "is the line of an earlier problem")
        seen.add(problem["line"])
    if kept:
        for key in LINK_FIELDS:
            if fields[key] is not None:
                raise _Bad(f"answer.{key}", "is not null when there are problems")
        return {**fields, "problems": kept}
    for key in LINK_FIELDS:
        if key != "pay_within_minutes" and fields[key] is None:
            raise _Bad(f"answer.{key}", "is null when there are no problems")
    minutes = fields["pay_within_minutes"]
    return {"link": _ref(fields["link"], "answer.link"),
            "url": _url(fields["url"], "answer.url"),
            "expires_at": _moment(fields["expires_at"], "answer.expires_at"),
            "pay_within_minutes": None if minutes is None else _count_from_one(minutes, "answer.pay_within_minutes"),
            "subtotal": _money(fields["subtotal"], "answer.subtotal"),
            "problems": []}


def _link_problem(value: object, where: str, lines: list) -> dict:
    data = _object(value, where)
    line = _count_from_one(_field(data, "line", where), f"{where}.line")
    if line > len(lines):
        raise _Bad(f"{where}.line", "is past the lines sent")
    problem = {"line": line, "reason": _one_of(_field(data, "reason", where), LINK_PROBLEMS, f"{where}.reason")}
    available = data.get("available")
    if available is not None:
        if problem["reason"] != "too_many":
            raise _Bad(f"{where}.available", "is given for a reason other than too_many")
        available = _count_from_one(available, f"{where}.available")
        # The limit is on the item, whatever the variant, so the lines of the same item add up.
        item = lines[line - 1]["item"]
        wanted = sum(sent["quantity"] for sent in lines if sent["item"] == item)
        if available >= wanted:
            raise _Bad(f"{where}.available", "is not fewer than the lines of this item ask for")
        problem["available"] = available
    return problem


def _moment(value: object, where: str) -> str:
    match = _MOMENT.fullmatch(value) if isinstance(value, str) else None
    if match is not None:
        try:
            datetime(*(int(part) for part in match.groups()))
            return value
        except ValueError:
            pass
    raise _Bad(where, "is not a UTC time YYYY-MM-DDTHH:MM:SSZ")


def _url(value: object, where: str) -> str:
    """`https`, a host and no account or port, visible ASCII without a backslash, at most `URL_CHARS`."""
    if not isinstance(value, str) or not value:
        raise _Bad(where, "is not text")
    if len(value) > URL_CHARS:
        raise _Bad(where, f"is longer than {URL_CHARS} characters")
    if any(not "!" <= char <= "~" for char in value):
        raise _Bad(where, "has a character that is not visible ASCII")
    if "\\" in value:
        raise _Bad(where, "has a backslash")
    if not value.startswith("https://"):
        raise _Bad(where, "is not https")
    host = _host(value)
    if "@" in host:
        raise _Bad(where, "has an account")
    if ":" in host:
        raise _Bad(where, "has a port")
    if not host:
        raise _Bad(where, "has no host")
    if _HOST.fullmatch(host) is None:
        raise _Bad(where, "has a host that is not a domain name")
    return value


def _host(url: str) -> str:
    # What comes after `https://` up to the path, the query or the fragment.
    return re.split(r"[/?#]", url[len("https://"):], maxsplit=1)[0]


def link_host_allowed(url: object, hosts: Iterable[str] | None) -> bool:
    """Whether `url` keeps the rules and its host is one of `hosts`, letter for letter but for case.

    A subdomain of a host is not that host; no hosts allows none.
    """
    try:
        _url(url, "url")
    except _Bad:
        return False
    host = _host(url).lower()
    return any(isinstance(allowed, str) and allowed.lower() == host for allowed in hosts or ())


def without_link(data: dict) -> dict:
    """The share of a checked cart link the model, the console and the history get; `data` is left as it was.

    `url` and `link` are taken out and `link_ready` says whether there was a
    link; the subtotal, the expiry, the time to pay and the problems stay.
    """
    share = {key: copy.deepcopy(value) for key, value in data.items() if key not in ("link", "url")}
    share["link_ready"] = data.get("link") is not None
    return share


# -- restricted kinds (SUPPORT_CONTRACT_V1.md 12.5) --------------------------------


def withhold_restricted(role: str, data: dict | None, opened: Iterable[str]) -> Withheld:
    """A checked answer without the products and categories not sold here; `data` itself is left as it was.

    Each product, category, next level and suggestion is judged by its own
    `restricted`, never its parent's; a category taken out takes its next level
    with it. `withheld` counts the `items` taken out, `suggestions_withheld` the
    suggestions; a category that keeps but loses some of its next level says
    `children_withheld`, and the answer says the sum in its own
    `children_withheld`, which trimming the kept copy never drops. `total` and
    `available_items` stay, so the two sides still agree. A count is written
    only when something was taken out. Roles other than the catalog's come back
    as they were.
    """
    opened = frozenset(opened) & OPENABLE
    if not isinstance(data, dict) or role not in (CATALOG_BROWSE, CATALOG_SEARCH, CATALOG_ITEM):
        return Withheld(data)
    data = copy.deepcopy(data)
    if role == CATALOG_ITEM:
        forbidden = data.get("restricted") in FORBIDDEN
        return Withheld(_plain(data) if _shown(data, opened) else None, forbidden)
    entries = data.get("items", []) + data.get("suggestions", [])
    forbidden = any(entry.get("restricted") in FORBIDDEN
                    or any(child.get("restricted") in FORBIDDEN for child in entry.get("children", []))
                    for entry in entries)
    if data.get("kind") == "categories":
        _withhold_categories(data, opened)
    else:
        items = [_plain(product) for product in data["items"] if _shown(product, opened)]
        suggestions = [suggestion for suggestion in data["suggestions"] if _shown(suggestion, opened)]
        _note(data, "withheld", len(data["items"]) - len(items))
        _note(data, "suggestions_withheld", len(data["suggestions"]) - len(suggestions))
        data["items"], data["suggestions"] = items, suggestions
    return Withheld(data, forbidden)


def _shown(entry: dict, opened: frozenset[str]) -> bool:
    # Not written, `health`, or opened; anything else, a kind not known too, is taken out.
    restricted = entry.get("restricted")
    return restricted is None or restricted == HEALTH or restricted in opened


def _plain(product: dict) -> dict:
    if product.get("restricted") == HEALTH:
        product.pop("description", None)
        product.pop("offer", None)
    return product


def _note(holder: dict, key: str, count: int) -> None:
    if count:
        holder[key] = count


def _withhold_categories(data: dict, opened: frozenset[str]) -> None:
    items = []
    children_withheld = 0
    for category in data["items"]:
        if not _shown(category, opened):
            continue
        children = [child for child in category["children"] if _shown(child, opened)]
        _note(category, "children_withheld", len(category["children"]) - len(children))
        children_withheld += len(category["children"]) - len(children)
        category["children"] = children
        items.append(category)
    _note(data, "withheld", len(data["items"]) - len(items))
    _note(data, "children_withheld", children_withheld)
    data["items"] = items
