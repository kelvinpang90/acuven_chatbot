"""A business system kept in memory, for the acceptance run's tests (CHAT-TASK-204; 205 and 206 use it too).

DESIGN_CAPABILITY_PACKS.md 4.2 and 13.6. `shop` makes a shop that keeps to the
contract, of as many categories, next levels and products as asked; `fault`
makes it get exactly one thing wrong, or have one thing happen part way, and
keep to the contract in everything else. Its `read` and `preview` are the two
functions app.integrations.acceptance takes, and every call is kept in `calls`
as (role, input, member), so a test can tell what was asked and how often.

Products are `SKU-00001` on, in the order made: each top category's own ones,
then those of its next level, then the ones in no category. Their names are
`Widget 1` on, `小部件1号` and `Barang 1` for the other languages asked for.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from app.integrations import manifest as manifests
from app.integrations.acceptance import Reply

PAGE = 10
SUGGESTIONS = 5
BROWSE = "catalog.browse"
SEARCH = "catalog.search"
ITEM = "catalog.item"

# One thing wrong each.
DUPLICATES = "duplicates"          # the first category of two pages or more repeats page 1's first product on page 2
COUNT = "count"                    # the first top category's available_items is one more than it lists
SEARCH_MISS = "search_miss"        # the search never finds the first product
NO_SUGGESTIONS = "no_suggestions"  # a search that finds nothing suggests nothing
ITEM_MISSING = "item_missing"      # catalog.item answers NOT_FOUND for the first product, which is still listed
ITEM_OTHER = "item_other"          # catalog.item answers the second product when asked for the first
BAD_ITEM = "bad_item"              # catalog.item's answer for the first product has no `tax`
TOBACCO = "tobacco"                # the first product is tobacco
# Things that happen part way, and are not wrong.
SELL_ONE = "sell_one"              # the first category of three pages or more sells its first product once its page 1 is read
REMOVE_ALL = "remove_all"          # every product is taken off the shop at the first catalog.item
SELL_ALL = "sell_all"              # every product sells out at the first search, which then lists no sold-out one
FAULTS = (DUPLICATES, COUNT, SEARCH_MISS, NO_SUGGESTIONS, ITEM_MISSING, ITEM_OTHER, BAD_ITEM, TOBACCO,
          SELL_ONE, REMOVE_ALL, SELL_ALL)

SECONDS = 0.01


@dataclass
class Category:
    ref: str
    name: dict
    parent: str | None = None
    restricted: str | None = None


@dataclass
class Product:
    ref: str
    name: dict
    category: str | None
    stock: str = "in"
    restricted: str | None = None
    removed: bool = False


@dataclass
class FakeShop:
    categories: list[Category]
    products: list[Product]
    fault: str | None = None
    # A search that finds nothing answers a few products all the same, and no suggestions.
    fuzzy: bool = False
    # Every call of `unreached_role` (None for every role) is not reached, this way.
    unreached: str | None = None
    unreached_role: str | None = None
    # The seconds a call took, by its number from 1; SECONDS for the rest.
    seconds: dict[int, float] = field(default_factory=dict)
    calls: list[tuple[str, dict, str | None]] = field(default_factory=list)
    previews: list[tuple[str, dict, str | None]] = field(default_factory=list)
    _happened: bool = False

    def __post_init__(self) -> None:
        self._parent = {category.ref: category.parent for category in self.categories}
        self._children: dict[str, list[Category]] = {category.ref: [] for category in self.categories}
        for category in self.categories:
            if category.parent is not None:
                self._children[category.parent].append(category)
        order = [category.ref for category in self._in_order()]
        sizes = self._available()
        self._two_pages = next((ref for ref in order if sizes[ref] > PAGE), None)
        self._three_pages = next((ref for ref in order if sizes[ref] > 2 * PAGE), None)

    # -- the two functions ---------------------------------------------------------

    def read(self, role: str, input: dict, member: str | None = None) -> Reply:
        self.calls.append((role, dict(input), member))
        seconds = self.seconds.get(len(self.calls), SECONDS)
        if self.unreached is not None and self.unreached_role in (None, role):
            return Reply(unreached=self.unreached, seconds=seconds)
        answer = {BROWSE: self._browse, SEARCH: self._search, ITEM: self._item}.get(role)
        if answer is None:
            return Reply(unreached="no_capability", seconds=seconds)
        data, error = answer(input)
        return Reply(data=data, error=error, seconds=seconds)

    def preview(self, role: str, input: dict, member: str | None = None) -> Reply:
        self.previews.append((role, dict(input), member))
        return Reply(unreached="no_capability", seconds=SECONDS)

    def asked(self, role: str, **input) -> list[dict]:
        """The inputs of the calls of `role` that had all of `input`."""
        return [sent for asked, sent, _ in self.calls
                if asked == role and all(sent.get(key) == value for key, value in input.items())]

    # -- the catalog ---------------------------------------------------------------

    def _in_order(self) -> list[Category]:
        ordered = []
        for top in self.categories:
            if top.parent is None:
                ordered.append(top)
                ordered.extend(self._children[top.ref])
        return ordered

    def _in_stock(self, product: Product) -> bool:
        return not product.removed and product.stock != "out"

    def _listed(self, ref: str) -> list[Product]:
        return [product for product in self.products if self._in_stock(product) and product.category is not None
                and ref in (product.category, self._parent[product.category])]

    def _available(self) -> dict[str, int]:
        counts = {category.ref: 0 for category in self.categories}
        for product in self.products:
            if product.category is not None and self._in_stock(product):
                counts[product.category] += 1
                if self._parent[product.category] is not None:
                    counts[self._parent[product.category]] += 1
        return counts

    def _category(self, category: Category, counts: dict[str, int], children: bool) -> dict:
        written = {"ref": category.ref, "name": category.name, "available_items": counts[category.ref]}
        if category.restricted is not None:
            written["restricted"] = category.restricted
        if children:
            written["children"] = [self._category(child, counts, children=False)
                                   for child in self._children[category.ref]]
        return written

    def _product(self, product: Product) -> dict:
        return {"ref": product.ref, "name": product.name, "price": {"amount": "12.90", "currency": "MYR"},
                "tax": "included", "stock": product.stock, "quantity": 0 if product.stock == "out" else 7,
                "restricted": product.restricted}

    @staticmethod
    def _page(entries: list, page: int, **more) -> dict:
        pages = max(1, -(-len(entries) // PAGE))
        return {**more, "total": len(entries), "page": page, "pages": pages,
                "items": entries[(page - 1) * PAGE:page * PAGE]}

    def _browse(self, input: dict) -> tuple[dict | None, str | None]:
        page = input.get("page", 1)
        ref = input.get("category")
        if ref in (None, ""):
            counts = self._available()
            tops = [self._category(top, counts, children=True) for top in self.categories if top.parent is None]
            if self.fault == COUNT and tops:
                tops[0]["available_items"] += 1
            uncategorised = sum(1 for product in self.products
                                if product.category is None and self._in_stock(product))
            return self._page(tops, page, kind="categories", uncategorised=uncategorised), None
        if ref not in self._parent:
            return None, "NOT_FOUND"
        listed = self._listed(ref)
        data = self._page([self._product(product) for product in listed], page, kind="products", suggestions=[])
        if self.fault == DUPLICATES and ref == self._two_pages and page == 2:
            data["items"][0] = self._product(listed[0])
        if self.fault == SELL_ONE and ref == self._three_pages and page == 1 and not self._happened:
            self._happened = True
            listed[0].stock = "out"
        return data, None

    def _matches(self, product: Product, query: str) -> bool:
        if query == product.ref:
            return True
        words = query.lower().split()
        return any(set(words) <= set(name.lower().split()) for name in product.name.values())

    def _search(self, input: dict) -> tuple[dict | None, str | None]:
        if self.fault == SELL_ALL and not self._happened:
            self._happened = True
            for product in self.products:
                product.stock = "out"
        query, page = input["query"], input.get("page", 1)
        shown = [product for product in self.products
                 if not product.removed and not (self.fault == SELL_ALL and product.stock == "out")]
        found = [product for product in shown if self._matches(product, query)
                 and not (self.fault == SEARCH_MISS and product is self.products[0])]
        suggestions = []
        if not found and self.fuzzy:
            found = [product for product in shown if self._in_stock(product)][:3]
        elif not found and self.fault != NO_SUGGESTIONS:
            counts = self._available()
            suggestions = [self._category(top, counts, children=False)
                           for top in self.categories if top.parent is None][:SUGGESTIONS]
        data = self._page([self._product(product) for product in found], page, kind="products",
                          suggestions=suggestions)
        return data, None

    def _item(self, input: dict) -> tuple[dict | None, str | None]:
        if self.fault == REMOVE_ALL and not self._happened:
            self._happened = True
            for product in self.products:
                product.removed = True
        product = next((known for known in self.products if known.ref == input["item"] and not known.removed), None)
        if product is None:
            return None, "NOT_FOUND"
        first = product is self.products[0]
        if first and self.fault == ITEM_MISSING:
            return None, "NOT_FOUND"
        if first and self.fault == ITEM_OTHER:
            product = self.products[1]
        data = {**self._product(product), "description": "Something to sell.", "variants": []}
        if first and self.fault == BAD_ITEM:
            del data["tax"]
        return data, None


def _name(number: int, languages: tuple[str, ...], long_names: bool) -> dict:
    name = {"en": f"Widget {number}" + (" extra" * 24 if long_names else "")}
    if "zh" in languages:
        name["zh"] = f"小部件{number}号"
    if "ms" in languages:
        name["ms"] = f"Barang {number}"
    return name


def shop(*, categories: int = 3, items: int = 3, children: int = 0, direct: int = 0, big: int | None = None,
         uncategorised: int = 0, languages: tuple[str, ...] = ("en",), long_names: bool = False,
         alcohol: bool = False, fault: str | None = None, **options) -> FakeShop:
    """A shop of `categories` top categories, each with `children` next levels.

    Each category with no next level, and each next level, has `items`
    products; `big` instead for the first of them. A top category with next
    levels has `direct` products of its own as well. `alcohol` makes the first
    top category, its next levels and all their products alcohol. `options`
    are FakeShop's.
    """
    if fault is not None and fault not in FAULTS:
        raise ValueError("not a fault the fake shop knows")
    made_categories: list[Category] = []
    made_products: list[Product] = []

    def add(category: str | None) -> None:
        number = len(made_products) + 1
        made_products.append(Product(f"SKU-{number:05d}", _name(number, languages, long_names), category))

    for index in range(1, categories + 1):
        restricted = "alcohol" if alcohol and index == 1 else None
        top = Category(f"CAT-{index}", {"en": f"Aisle {index}"}, restricted=restricted)
        made_categories.append(top)
        leaves = []
        for below in range(1, children + 1):
            child = Category(f"CAT-{index}-{below}", {"en": f"Aisle {index} shelf {below}"}, top.ref, restricted)
            made_categories.append(child)
            leaves.append(child.ref)
        for _ in range(direct if leaves else 0):
            add(top.ref)
        for position, leaf in enumerate(leaves or [top.ref]):
            for _ in range(big if big is not None and index == 1 and position == 0 else items):
                add(leaf)
    for _ in range(uncategorised):
        add(None)
    if alcohol:
        for product in made_products:
            if product.category in ("CAT-1", *(f"CAT-1-{below}" for below in range(1, children + 1))):
                product.restricted = "alcohol"
    if fault == TOBACCO and made_products:
        made_products[0].restricted = "tobacco"
    return FakeShop(made_categories, made_products, fault=fault, **options)


def _capability(name: str, role: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "role": role, "title": {"en": "A title"}, "description": "Something.",
            "risk": "read", "requires_customer": False,
            "input_schema": {"type": "object", "properties": properties, "required": required,
                             "additionalProperties": False}}


def catalog_manifest(query_chars: int = 100) -> manifests.Manifest:
    """A shop's manifest with a ready catalog pack; its search takes a `query` of at most `query_chars`."""
    text, page = {"type": "string", "maxLength": 100}, {"type": "integer", "minimum": 1}
    written = {
        "contract_version": "1.2",
        "system": {"kind": "shop", "name": "Shop"},
        "packs": ["catalog"],
        "capabilities": [
            _capability("shop_browse", BROWSE, {"category": text, "page": page}, []),
            _capability("shop_search", SEARCH, {"query": {"type": "string", "maxLength": query_chars},
                                                "page": page}, ["query"]),
            _capability("shop_item", ITEM, {"item": text}, ["item"]),
        ],
    }
    read = manifests.read_manifest(json.dumps(written).encode("utf-8"), "shop")
    assert isinstance(read, manifests.Manifest), read
    return read
