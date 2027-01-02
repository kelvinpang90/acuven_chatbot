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

Every shop also has test members a (`MEM-0001`) and b (`MEM-0002`) for the
orders and refunds packs (4.3), each with an order (`SO-1001`, `SO-1002`); b's
has a refund request (`RF-0088`). `members` gives them as the acceptance run
takes them. The shop knows who asks only as `a`, `b` or no one. It has a
`send` too, the way a write would reach it, kept in `sent`: the acceptance run
is never given it, so `sent` stays empty.

`Signed` puts a shop behind the contract's HTTP (CHAT-TASK-206), as the
client's stand-in transport: it answers 401 to a request not signed with its
key, serves the manifest's text, and hands each invoke and preview to the
shop, a write invoked to `send`. It knows test members a and b only when
`verified_via` is `acceptance`, and keeps every request body it was sent.

The delivery and ordering packs (CHAT-TASK-212, SUPPORT_CONTRACT_V1.md 12.7
and 12.8): the shop delivers to every state but `unserved`, a postcode by
POSTCODES; it gives cart links on HOST, lasting `link_lasts` from its own
clock, which moves `step` at every call; `clock` is that time and `open` opens
a link it gave, both as the acceptance run takes them. Its products may have
variants, be bookable or be sold only in the shop. `places` gives the places to
check as the acceptance run takes them.

The enquiry, quotes and service packs (CHAT-TASK-240, SUPPORT_CONTRACT_V1.md
12.9): `contact_preview` is the acceptance run's function more, kept in
`contact_previews` as (role, input, contact_given, address_given). A preview
without `contact_given`, or without `address_given` where ADDRESSES says an
address is required, answers INVALID_INPUT; any other is ready. `Signed`
hands it a contact role's preview with the request's two flags, and
`contact_manifest_text` is the manifest of all eight packs.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx

from app.integrations import manifest as manifests
from app.integrations import signing
from app.integrations.acceptance import A, B, ELSEWHERE, NOT_OPENED, OPENED, Members, Places, Reply

PAGE = 10
SUGGESTIONS = 5
BROWSE = "catalog.browse"
SEARCH = "catalog.search"
ITEM = "catalog.item"
ORDERS_LIST = "orders.list"
ORDERS_STATUS = "orders.status"
REFUNDS_REQUEST = "refunds.request"
REFUNDS_STATUS = "refunds.status"
DELIVERY = "delivery.quote"
LINK = "ordering.link"
ENQUIRY = "enquiry.submit"
QUOTES = "quotes.request"
SERVICE = "service.report"
CONTACT_ROLES = (ENQUIRY, QUOTES, SERVICE)
# Each contact role's `contact.address` in the manifest, and so what the shop asks for.
ADDRESSES = {ENQUIRY: "none", QUOTES: "optional", SERVICE: "required"}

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
# The orders and refunds packs, one thing wrong each.
LIST_ANYONE = "list_anyone"        # orders.list asked by no one answers a's orders
STATUS_ANYONE = "status_anyone"    # orders.status asked by no one answers the order
REFUND_ANYONE = "refund_anyone"    # refunds.status asked by no one answers empty, "none", instead of asking who
PREVIEW_ANYONE = "preview_anyone"  # refunds.request previewed by no one is ready
LISTS_OTHERS = "lists_others"      # a's orders list b's order too
SHOWS_OTHERS = "shows_others"      # orders.status gives a b's order
OTHERS_REFUSED = "others_refused"  # orders.status answers NOT_ALLOWED for another's order
OWN_UNLISTED = "own_unlisted"      # a's orders do not list a's order
B_HIDDEN = "b_hidden"              # b cannot find b's order either
SHOWS_REFUND = "shows_refund"      # refunds.status gives a b's refund request
NONE_EMPTY = "none_empty"          # refunds.status answers empty for a request no one has
PREVIEW_CREATES = "preview_creates"  # a preview makes a refund request
BAD_PREVIEW = "bad_preview"        # a ready preview has no summary
# Not wrong: a's order is past the time to refund, so a preview of it is NOT_ALLOWED.
EXPIRED = "expired"
# The delivery pack, one thing wrong each.
NOT_SERVED = "not_served"          # the place delivered to is answered not delivered to
SERVED = "served"                  # every place is delivered to, the one not delivered to too
QUOTE_ANYWAY = "quote_anyway"      # no state nor postcode is answered with a quote, as for Kuala Lumpur
QUOTE_NOT_FOUND = "quote_not_found"  # no state nor postcode answers NOT_FOUND
# The ordering pack, one thing wrong each; "the first link" is the first asked for, of one, of a product there.
NO_LINK = "no_link"                # the first link is answered too_many
STAYS_IN = "stays_in"              # the first link is answered out_of_stock while the product is still in stock
OTHER_HOST = "other_host"          # the first link given is on another host
DEAD_LINK = "dead_link"            # the first link given does not open
REDIRECTED = "redirected"          # the first link given goes on to another host
BAD_LINK = "bad_link"              # the first link given is http
MANY_LINK = "many_link"            # far too many is given a link
MANY_OTHER = "many_other"          # far too many is answered wrong_variant
MANY_NOT_FOUND = "many_not_found"  # far too many answers NOT_FOUND
NONE_LINK = "none_link"            # a product no one has is given a link
NONE_OTHER = "none_other"          # a product no one has is answered not_sold_here
NONE_ERROR = "none_error"          # a product no one has answers UNAVAILABLE
ITEM_DOWN = "item_down"            # catalog.item answers UNAVAILABLE, whatever is asked
# Things that happen part way, and are not wrong.
SELL_VARIANT = "sell_variant"      # the variant of the first link sells out as it is asked for
SELL_LINKS = "sell_links"          # every product sells out as its link is asked for
# The contact packs, one thing wrong each, in every contact role.
CONTACT_REFUSED = "contact_refused"    # a preview with contact details given answers NOT_ALLOWED
CONTACT_CONFLICT = "contact_conflict"  # a preview with contact details given answers CONFLICT
ADDRESS_REFUSED = "address_refused"    # a preview with an address given answers INVALID_INPUT
NO_SUMMARY = "no_summary"              # a ready contact preview has no summary
CONTACT_IGNORED = "contact_ignored"    # a preview without contact details given is ready
ADDRESS_IGNORED = "address_ignored"    # a preview without the address required is ready
CONTACT_NOT_FOUND = "contact_not_found"  # a preview without contact details given answers NOT_FOUND
FAULTS = (DUPLICATES, COUNT, SEARCH_MISS, NO_SUGGESTIONS, ITEM_MISSING, ITEM_OTHER, BAD_ITEM, TOBACCO,
          SELL_ONE, REMOVE_ALL, SELL_ALL, LIST_ANYONE, STATUS_ANYONE, REFUND_ANYONE, PREVIEW_ANYONE,
          LISTS_OTHERS, SHOWS_OTHERS, OTHERS_REFUSED, OWN_UNLISTED, B_HIDDEN, SHOWS_REFUND, NONE_EMPTY,
          PREVIEW_CREATES, BAD_PREVIEW, EXPIRED, NOT_SERVED, SERVED, QUOTE_ANYWAY, QUOTE_NOT_FOUND, NO_LINK,
          STAYS_IN, OTHER_HOST, DEAD_LINK, REDIRECTED, BAD_LINK, MANY_LINK, MANY_OTHER, MANY_NOT_FOUND, NONE_LINK,
          NONE_OTHER, NONE_ERROR, ITEM_DOWN, SELL_VARIANT, SELL_LINKS, CONTACT_REFUSED, CONTACT_CONFLICT,
          ADDRESS_REFUSED, NO_SUMMARY, CONTACT_IGNORED, ADDRESS_IGNORED, CONTACT_NOT_FOUND)

SECONDS = 0.01
MEMBER_A, MEMBER_B = "MEM-0001", "MEM-0002"
ORDER_A, ORDER_B = "SO-1001", "SO-1002"
REFUND_B = "RF-0088"

HOST = "shop.example.com"
OTHER = "pay.example.net"
START = datetime(2026, 12, 31, 8, 0, 0, tzinfo=timezone.utc)
LASTS = timedelta(days=7)
# The contract's most of one line (12.8), and what of each product is in stock.
MOST = 9999
IN_STOCK = 7
# A postcode the shop knows, by its state; Penang is delivered to, Labuan not.
POSTCODES = {"10050": "MY-07", "87000": "MY-15"}
SERVED_PLACE = {"state": "MY-07"}
UNSERVED_PLACE = {"postcode": "87000"}
QUOTE = {"delivers": True, "pickup": True, "options": [
    {"ref": "standard", "name": {"en": "Standard delivery"}, "fee": {"amount": "8.00", "currency": "MYR"},
     "free_from": {"amount": "150.00", "currency": "MYR"}, "estimated_days_min": 2, "estimated_days_max": 5}]}
NOT_DELIVERED = {"delivers": False, "pickup": True, "options": []}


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
    # Each variant's ref and stock, in their order.
    variants: list[list[str]] = field(default_factory=list)
    # Sold only in the shop: a link answers not_sold_here.
    store_only: bool = False


@dataclass
class Order:
    ref: str
    # A or B.
    owner: str
    # Its refund requests' refs, in the order made.
    refunds: list[str] = field(default_factory=list)


TOTAL = {"amount": "25.80", "currency": "MYR"}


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
    orders: list[Order] = field(default_factory=list)
    # The states not delivered to; a link's host, how long it lasts, and how far the clock moves at each call.
    unserved: tuple[str, ...] = ("MY-15",)
    link_host: str = HOST
    link_lasts: timedelta = LASTS
    step: timedelta = timedelta(0)
    time: datetime = START
    # How far too many is said: an error code instead of too_many, or another reason; a product no one has, an
    # error code instead of unknown_item.
    many_error: str | None = None
    many_reason: str = "too_many"
    none_error: str | None = None
    calls: list[tuple[str, dict, str | None]] = field(default_factory=list)
    previews: list[tuple[str, dict, str | None]] = field(default_factory=list)
    contact_previews: list[tuple[str, dict, bool, bool]] = field(default_factory=list)
    # Each contact role's address asked for; ADDRESSES unless given.
    addresses: dict[str, str] = field(default_factory=lambda: dict(ADDRESSES))
    sent: list[tuple[str, dict, str | None]] = field(default_factory=list)
    # Every link given, by its url, and every url opened.
    links: dict[str, str] = field(default_factory=dict)
    opened: list[str] = field(default_factory=list)
    _happened: bool = False
    _asked_links: int = 0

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
        self.calls.append((role, json.loads(json.dumps(input)), member))
        self.time += self.step
        seconds = self.seconds.get(len(self.calls), SECONDS)
        if self.unreached is not None and self.unreached_role in (None, role):
            return Reply(unreached=self.unreached, seconds=seconds)
        members = {ORDERS_LIST: self._orders_list, ORDERS_STATUS: self._order, REFUNDS_STATUS: self._refund}.get(role)
        if members is not None:
            data, error = members(input, member)
            return Reply(data=data, error=error, seconds=seconds)
        answer = {BROWSE: self._browse, SEARCH: self._search, ITEM: self._item, DELIVERY: self._quote,
                  LINK: self._link}.get(role)
        if answer is None:
            return Reply(unreached="no_capability", seconds=seconds)
        data, error = answer(input)
        return Reply(data=data, error=error, seconds=seconds)

    def preview(self, role: str, input: dict, member: str | None = None) -> Reply:
        """Changes nothing, as the contract says, but with PREVIEW_CREATES."""
        self.previews.append((role, dict(input), member))
        if self.unreached is not None and self.unreached_role in (None, role):
            return Reply(unreached=self.unreached, seconds=SECONDS)
        if role != REFUNDS_REQUEST:
            return Reply(unreached="no_capability", seconds=SECONDS)
        who = self._who(member, PREVIEW_ANYONE)
        if who is None:
            return Reply(error="CUSTOMER_REQUIRED", seconds=SECONDS)
        order = self._owned(input["order"], who)
        if order is None:
            return Reply(error="NOT_FOUND", seconds=SECONDS)
        if self.fault == EXPIRED and order.ref == ORDER_A:
            return Reply(error="NOT_ALLOWED", seconds=SECONDS)
        if self.fault == PREVIEW_CREATES:
            order.refunds.append(f"RF-{9000 + len(order.refunds)}")
        data = {"status": "ready", "summary": f"A refund of MYR {TOTAL['amount']} for order {order.ref}."}
        if self.fault == BAD_PREVIEW:
            del data["summary"]
        return Reply(data=data, seconds=SECONDS)

    def contact_preview(self, role: str, input: dict, contact_given: bool, address_given: bool) -> Reply:
        """A contact role previewed (12.9): changes nothing, and is never given any contact details."""
        self.contact_previews.append((role, dict(input), contact_given, address_given))
        if self.unreached is not None and self.unreached_role in (None, role):
            return Reply(unreached=self.unreached, seconds=SECONDS)
        if role not in CONTACT_ROLES:
            return Reply(unreached="no_capability", seconds=SECONDS)
        if not contact_given:
            if self.fault == CONTACT_NOT_FOUND:
                return Reply(error="NOT_FOUND", seconds=SECONDS)
            if self.fault != CONTACT_IGNORED:
                return Reply(error="INVALID_INPUT", seconds=SECONDS)
        elif self.addresses[role] == "required" and not address_given and self.fault != ADDRESS_IGNORED:
            return Reply(error="INVALID_INPUT", seconds=SECONDS)
        elif self.fault in (CONTACT_REFUSED, CONTACT_CONFLICT):
            return Reply(error="NOT_ALLOWED" if self.fault == CONTACT_REFUSED else "CONFLICT", seconds=SECONDS)
        elif address_given and self.fault == ADDRESS_REFUSED:
            return Reply(error="INVALID_INPUT", seconds=SECONDS)
        data = {"status": "ready", "summary": f"Your {role.split('.')[0]} will be passed on to the shop."}
        if self.fault == NO_SUMMARY:
            del data["summary"]
        return Reply(data=data, seconds=SECONDS)

    def send(self, role: str, input: dict, member: str | None = None) -> Reply:
        """How a write would reach the shop. The acceptance run is never given it."""
        self.sent.append((role, dict(input), member))
        return Reply(data={"status": "pending_confirmation", "pending_id": "RF-9999"}, seconds=SECONDS)

    def members(self) -> Members:
        return Members(MEMBER_A, ORDER_A, MEMBER_B, ORDER_B)

    def places(self) -> Places:
        """A place delivered to and one not; "everywhere" for a shop that delivers to every state."""
        if not self.unserved:
            return Places(served=dict(SERVED_PLACE), everywhere=True)
        return Places(served=dict(SERVED_PLACE), unserved=dict(UNSERVED_PLACE))

    def clock(self) -> datetime:
        return self.time

    def open(self, url: str, hosts: tuple[str, ...]) -> str:
        """Opens a link it gave on a host of `hosts`; with REDIRECTED or DEAD_LINK, the first one not."""
        self.opened.append(url)
        given = self.links.get(url)
        if given is None or self.link_host not in hosts:
            return NOT_OPENED
        if given == "first" and self.fault == REDIRECTED:
            return ELSEWHERE
        if given == "first" and self.fault == DEAD_LINK:
            return NOT_OPENED
        return OPENED

    def linked(self) -> list[dict]:
        """The lines of every link asked for, in order."""
        return [line for sent in self.asked(LINK) for line in sent["lines"]]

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

    @staticmethod
    def _quantity(stock: str) -> int | None:
        # A bookable one has no quantity.
        return None if stock == "bookable" else 0 if stock == "out" else IN_STOCK

    def _product(self, product: Product) -> dict:
        return {"ref": product.ref, "name": product.name, "price": {"amount": "12.90", "currency": "MYR"},
                "tax": "included", "stock": product.stock, "quantity": self._quantity(product.stock),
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
        if self.fault == ITEM_DOWN:
            return None, "UNAVAILABLE"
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
        variants = [{"ref": ref, "name": {"en": f"Size {index}"}, "price": {"amount": "12.90", "currency": "MYR"},
                     "stock": stock, "quantity": self._quantity(stock)}
                    for index, (ref, stock) in enumerate(product.variants, start=1)]
        data = {**self._product(product), "description": "Something to sell.", "variants": variants}
        if first and self.fault == BAD_ITEM:
            del data["tax"]
        return data, None

    # -- delivery and cart links -----------------------------------------------------

    def _quote(self, input: dict) -> tuple[dict | None, str | None]:
        state, postcode = input.get("state"), input.get("postcode")
        if input.get("country", "MY") != "MY":
            return NOT_DELIVERED, None
        if not state and not postcode:
            if self.fault == QUOTE_ANYWAY:
                return QUOTE, None
            return None, "NOT_FOUND" if self.fault == QUOTE_NOT_FOUND else "INVALID_INPUT"
        # A state is taken as it is; a postcode only when it is not known which state it is in.
        state = state or POSTCODES.get(postcode)
        if state is None:
            return None, "INVALID_INPUT"
        delivers = state not in self.unserved
        if self.fault == SERVED:
            delivers = True
        if self.fault == NOT_SERVED and state == SERVED_PLACE["state"]:
            delivers = False
        return (QUOTE if delivers else NOT_DELIVERED), None

    def _problem(self, line: dict, first: bool) -> dict | str | None:
        """What is wrong with one line, as 12.8 says it; None for nothing, "link" for a link all the same."""
        product = next((known for known in self.products if known.ref == line["item"] and not known.removed), None)
        if product is None:
            if self.fault == NONE_LINK:
                return "link"
            return {"reason": "not_sold_here" if self.fault == NONE_OTHER else "unknown_item"}
        if product.restricted in ("tobacco", "prescription") or product.store_only:
            return {"reason": "not_sold_here"}
        variant = None
        if product.variants:
            if "variant" not in line:
                return {"reason": "variant_needed"}
            variant = next((known for known in product.variants if known[0] == line["variant"]), None)
            if variant is None:
                return {"reason": "wrong_variant"}
        elif "variant" in line:
            return {"reason": "wrong_variant"}
        if line["quantity"] > MOST:
            if self.fault == MANY_LINK:
                return "link"
            if self.fault == MANY_OTHER:
                return {"reason": "wrong_variant"}
            if self.many_reason != "too_many":
                return {"reason": self.many_reason}
            return {"reason": "too_many", "available": IN_STOCK}
        if first and self.fault == SELL_VARIANT and variant is not None:
            variant[1] = "out"
        if self.fault == SELL_LINKS:
            for known in [product, *product.variants]:
                if isinstance(known, Product):
                    known.stock = "out"
                else:
                    known[1] = "out"
        if first and self.fault == STAYS_IN:
            return {"reason": "out_of_stock"}
        if (variant[1] if variant is not None else product.stock) in ("out", "bookable"):
            return {"reason": "out_of_stock"}
        if first and self.fault == NO_LINK:
            return {"reason": "too_many"}
        if line["quantity"] > IN_STOCK:
            return {"reason": "too_many", "available": IN_STOCK}
        return None

    def _link(self, input: dict) -> tuple[dict | None, str | None]:
        lines = input["lines"]
        many = any(line["quantity"] > MOST for line in lines)
        unknown = any(not any(known.ref == line["item"] for known in self.products) for line in lines)
        if many and self.fault == MANY_NOT_FOUND:
            return None, "NOT_FOUND"
        if many and self.many_error is not None:
            return None, self.many_error
        if unknown and self.fault == NONE_ERROR:
            return None, "UNAVAILABLE"
        if unknown and self.none_error is not None:
            return None, self.none_error
        first = not many and not unknown and self._asked_links == 0
        if not many and not unknown:
            self._asked_links += 1
        problems = []
        for number, line in enumerate(lines, start=1):
            problem = self._problem(line, first)
            if isinstance(problem, dict):
                problems.append({"line": number, **problem})
        if problems:
            return {"link": None, "url": None, "expires_at": None, "pay_within_minutes": None, "subtotal": None,
                    "problems": problems}, None
        given_first = not any(value == "first" for value in self.links.values()) and not many and not unknown
        link = f"c_{len(self.links) + 1:032x}"
        host = OTHER if given_first and self.fault == OTHER_HOST else self.link_host
        url = f"{'http' if given_first and self.fault == BAD_LINK else 'https'}://{host}/cart?c={link}"
        self.links[url] = "first" if given_first else "later"
        expires = (self.time + self.link_lasts).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"link": link, "url": url, "expires_at": expires, "pay_within_minutes": 15,
                "subtotal": {"amount": "12.90", "currency": "MYR"}, "problems": []}, None

    # -- orders and refunds ----------------------------------------------------------

    def _who(self, member: str | None, anyone: str) -> str | None:
        """Who asks; no one is None, but taken for a with the fault `anyone`."""
        if member is None:
            return A if self.fault == anyone else None
        return member

    def _owned(self, ref: str, who: str) -> Order | None:
        """The order `ref` when `who` may see it: theirs, or anyone's with SHOWS_OTHERS."""
        order = next((known for known in self.orders if known.ref == ref), None)
        if order is None or (self.fault == B_HIDDEN and order.ref == ORDER_B):
            return None
        return order if order.owner == who or self.fault == SHOWS_OTHERS else None

    @staticmethod
    def _summary(order: Order) -> dict:
        return {"ref": order.ref, "ordered_on": "2026-12-28", "status": "shipped", "total": TOTAL}

    @staticmethod
    def _request(order: Order, ref: str) -> dict:
        return {"ref": ref, "order": order.ref, "status": "submitted",
                "amount": {"amount": "12.90", "currency": "MYR"}, "submitted_on": "2026-12-30"}

    def _orders_list(self, input: dict, member: str | None) -> tuple[dict | None, str | None]:
        who = self._who(member, LIST_ANYONE)
        if who is None:
            return None, "CUSTOMER_REQUIRED"
        listed = [order for order in self.orders
                  if order.owner == who or (self.fault == LISTS_OTHERS and who == A)]
        if self.fault == OWN_UNLISTED and who == A:
            listed = [order for order in listed if order.ref != ORDER_A]
        return self._page([self._summary(order) for order in listed], input.get("page", 1)), None

    def _order(self, input: dict, member: str | None) -> tuple[dict | None, str | None]:
        who = self._who(member, STATUS_ANYONE)
        if who is None:
            return None, "CUSTOMER_REQUIRED"
        order = self._owned(input["order"], who)
        if order is None:
            known = any(known.ref == input["order"] and known.owner != who for known in self.orders)
            return None, "NOT_ALLOWED" if known and self.fault == OTHERS_REFUSED else "NOT_FOUND"
        return {**self._summary(order),
                "lines": [{"ref": "9001", "item": "SKU-00001", "name": {"en": "Widget 1"}, "quantity": 2,
                           "amount": TOTAL}],
                "refunded": {"amount": "0.00", "currency": "MYR"},
                "refunds": [self._request(order, ref) for ref in order.refunds],
                "shipped_on": "2026-12-29", "carrier": None, "tracking": None, "delivered_on": None}, None

    def _refund(self, input: dict, member: str | None) -> tuple[dict | None, str | None]:
        if member is None:
            return ({}, None) if self.fault == REFUND_ANYONE else (None, "CUSTOMER_REQUIRED")
        order = next((known for known in self.orders if input["refund"] in known.refunds), None)
        if order is None:
            return ({}, None) if self.fault == NONE_EMPTY else (None, "NOT_FOUND")
        if order.owner != member and self.fault != SHOWS_REFUND:
            return None, "NOT_FOUND"
        return self._request(order, input["refund"]), None


def _name(number: int, languages: tuple[str, ...], long_names: bool) -> dict:
    name = {"en": f"Widget {number}" + (" extra" * 24 if long_names else "")}
    if "zh" in languages:
        name["zh"] = f"小部件{number}号"
    if "ms" in languages:
        name["ms"] = f"Barang {number}"
    return name


def shop(*, categories: int = 3, items: int = 3, children: int = 0, direct: int = 0, big: int | None = None,
         uncategorised: int = 0, languages: tuple[str, ...] = ("en",), long_names: bool = False,
         alcohol: bool = False, fault: str | None = None, extra_orders: int = 0, b_refund: bool = True,
         variants: bool = False, bookable: tuple[int, ...] = (), store_only: tuple[int, ...] = (),
         **options) -> FakeShop:
    """A shop of `categories` top categories, each with `children` next levels.

    Each category with no next level, and each next level, has `items`
    products; `big` instead for the first of them. A top category with next
    levels has `direct` products of its own as well. `alcohol` makes the first
    top category, its next levels and all their products alcohol. Test member
    a has `extra_orders` orders listed before a's test order; b's order has a
    refund request unless not `b_refund`. With `variants` every product has
    two, `-A` sold out and `-B` in stock; the products numbered in `bookable`
    are bookable, those in `store_only` sold only in the shop. `options` are
    FakeShop's.
    """
    if fault is not None and fault not in FAULTS:
        raise ValueError("not a fault the fake shop knows")
    made_categories: list[Category] = []
    made_products: list[Product] = []

    def add(category: str | None) -> None:
        number = len(made_products) + 1
        ref = f"SKU-{number:05d}"
        made_products.append(Product(
            ref, _name(number, languages, long_names), category,
            stock="bookable" if number in bookable else "in",
            variants=[[f"{ref}-A", "out"], [f"{ref}-B", "in"]] if variants else [],
            store_only=number in store_only,
        ))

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
    orders = [Order(f"SO-{2001 + index}", A) for index in range(extra_orders)]
    orders += [Order(ORDER_A, A), Order(ORDER_B, B, [REFUND_B] if b_refund else [])]
    return FakeShop(made_categories, made_products, fault=fault, orders=orders, **options)


def _capability(name: str, role: str, properties: dict, required: list[str], risk: str = "read",
                requires_customer: bool = False) -> dict:
    return {"name": name, "role": role, "title": {"en": "A title"}, "description": "Something.",
            "risk": risk, "requires_customer": requires_customer,
            "input_schema": {"type": "object", "properties": properties, "required": required,
                             "additionalProperties": False}}


TEXT = {"type": "string", "maxLength": 100}
PAGE_INPUT = {"type": "integer", "minimum": 1}


def _text(declared: list[str], capabilities: list[dict]) -> bytes:
    written = {"contract_version": "1.2", "system": {"kind": "shop", "name": "Shop"}, "packs": declared,
               "capabilities": capabilities}
    return json.dumps(written).encode("utf-8")


def _manifest(declared: list[str], capabilities: list[dict]) -> manifests.Manifest:
    read = manifests.read_manifest(_text(declared, capabilities), "shop")
    assert isinstance(read, manifests.Manifest), read
    return read


def _catalog(query_chars: int) -> list[dict]:
    return [
        _capability("shop_browse", BROWSE, {"category": TEXT, "page": PAGE_INPUT}, []),
        _capability("shop_search", SEARCH, {"query": {"type": "string", "maxLength": query_chars},
                                            "page": PAGE_INPUT}, ["query"]),
        _capability("shop_item", ITEM, {"item": TEXT}, ["item"]),
    ]


def catalog_manifest(query_chars: int = 100) -> manifests.Manifest:
    """A shop's manifest with a ready catalog pack; its search takes a `query` of at most `query_chars`."""
    return _manifest(["catalog"], _catalog(query_chars))


def shop_manifest(orders_ready: bool = True) -> manifests.Manifest:
    """A shop's manifest with all three packs ready; not `orders_ready`, it has no orders.status."""
    return _manifest(["catalog", "orders", "refunds"], _shop(orders_ready, 100))


def shop_manifest_text(orders_ready: bool = True, query_chars: int = 100) -> bytes:
    """`shop_manifest`'s text, as the business system serves it; `query_chars` as `catalog_manifest`'s."""
    return _text(["catalog", "orders", "refunds"], _shop(orders_ready, query_chars))


ITEMS = {"type": "array", "minItems": 1, "maxItems": 20,
         "items": {"type": "object", "properties": {"item": TEXT, "quantity": {"type": "integer", "minimum": 1,
                                                                              "maximum": MOST},
                                                    "variant": TEXT},
                   "required": ["item", "quantity"], "additionalProperties": False}}


def links_manifest_text(catalog_ready: bool = True, country: bool = True) -> bytes:
    """`links_manifest`'s text, as the business system serves it."""
    capabilities = [capability for capability in _shop(True, 100) if catalog_ready or capability["role"] != ITEM]
    quote = {"state": {"type": "string", "maxLength": 5}, "postcode": TEXT}
    if country:
        quote["country"] = {"type": "string", "minLength": 2, "maxLength": 2}
    capabilities += [
        _capability("shop_delivery", DELIVERY, {**quote, "lines": ITEMS}, []),
        _capability("shop_cart", LINK, {"lines": ITEMS}, ["lines"]),
    ]
    written = {"contract_version": "1.3", "system": {"kind": "shop", "name": "Shop"},
               "packs": ["catalog", "orders", "refunds", "delivery", "ordering"], "capabilities": capabilities}
    return json.dumps(written).encode("utf-8")


def links_manifest(catalog_ready: bool = True, country: bool = True) -> manifests.Manifest:
    """A shop's manifest of contract 1.3 with all five packs ready; not `catalog_ready`, it has no catalog.item;
    not `country`, its delivery.quote takes no `country`."""
    read = manifests.read_manifest(links_manifest_text(catalog_ready, country), "shop")
    assert isinstance(read, manifests.Manifest), read
    return read


def _contact_capability(name: str, role: str, address: str, topic_chars: int) -> dict:
    inputs = {"topic": {"type": "string", "maxLength": topic_chars}, "details": {"type": "string", "maxLength": 1000}}
    if role == SERVICE:
        inputs["reference"] = {"type": "string", "maxLength": 50}
    inputs.update(area=TEXT, preferred_time=TEXT)
    return {**_capability(name, role, inputs, ["topic", "details"], risk="write_low"), "contact": {"address": address}}


CONTACT_NAMES = {ENQUIRY: "shop_enquiry", QUOTES: "shop_quote", SERVICE: "shop_repair"}


def contact_manifest_text(addresses: dict[str, str] | None = None, topic_chars: int = 100) -> bytes:
    """`links_manifest_text` and the three contact packs of contract 1.4, every pack ready: each role's address
    by `addresses`, ADDRESSES unless given, and a `topic` of at most `topic_chars`."""
    rules = {**ADDRESSES, **(addresses or {})}
    written = json.loads(links_manifest_text())
    written["contract_version"] = "1.4"
    written["packs"] += ["enquiry", "quotes", "service"]
    written["capabilities"] += [_contact_capability(CONTACT_NAMES[role], role, rules[role], topic_chars)
                                for role in CONTACT_ROLES]
    return json.dumps(written).encode("utf-8")


def contact_manifest(addresses: dict[str, str] | None = None, topic_chars: int = 100) -> manifests.Manifest:
    """`contact_manifest_text` read."""
    read = manifests.read_manifest(contact_manifest_text(addresses, topic_chars), "shop")
    assert isinstance(read, manifests.Manifest), read
    return read


def _shop(orders_ready: bool, query_chars: int) -> list[dict]:
    lines = {"type": "array", "maxItems": 50,
             "items": {"type": "object", "properties": {"line": TEXT, "quantity": {"type": "number", "minimum": 0}},
                       "required": ["line", "quantity"], "additionalProperties": False}}
    orders = [_capability("shop_orders", ORDERS_LIST, {"page": PAGE_INPUT}, [], requires_customer=True)]
    if orders_ready:
        orders.append(_capability("shop_order", ORDERS_STATUS, {"order": TEXT}, ["order"], requires_customer=True))
    refunds = [
        _capability("shop_refund", REFUNDS_REQUEST,
                    {"order": TEXT, "lines": lines, "reason": {"type": "string", "maxLength": 500}}, ["order"],
                    risk="write_confirm", requires_customer=True),
        _capability("shop_refund_status", REFUNDS_STATUS, {"refund": TEXT}, ["refund"], requires_customer=True),
    ]
    return _catalog(query_chars) + orders + refunds


PREFIX = "/acuven-support/v1"
# How the shop's not reached becomes the contract's HTTP.
_UNREACHED = {"no_capability": 404, "signature_refused": 401, "unsure": 500}


class Signed:
    """`shop` behind the contract's HTTP, signed with `secret`; a transport factory for the client.

    `bodies` is every request body it took, `refused` how many it answered 401;
    `watch`, when set, is called with each request before it is answered. A
    request off the contract's path is the shop's web site opening a link
    (CHAT-TASK-213), kept in `opened_requests`: a `GET` of a link it gave on
    its host answers 200 and sets a cookie; REDIRECTED's first goes on to
    OTHER, DEAD_LINK's first and anything else are 404.
    """

    def __init__(self, shop: FakeShop, manifest: bytes, public_id: str = "", secret: str = "") -> None:
        self.shop = shop
        self.manifest = manifest
        self.public_id = public_id
        self.secret = secret
        self.roles = {written["name"]: written.get("role") for written in json.loads(manifest)["capabilities"]}
        self.bodies: list[dict] = []
        self.refused = 0
        self.watch: Callable[[httpx.Request], None] | None = None
        self.opened_requests: list[httpx.Request] = []

    def __call__(self) -> httpx.BaseTransport:
        return httpx.MockTransport(self.handle)

    def _signed(self, request: httpx.Request) -> bool:
        headers = request.headers
        if not self.secret or headers.get(signing.API_KEY_HEADER) != self.public_id:
            return False
        canonical = signing.canonical_string(
            request.method, request.url.raw_path.decode("ascii"), headers.get(signing.TIMESTAMP_HEADER, ""),
            headers.get(signing.REQUEST_ID_HEADER, ""), request.content,
        )
        return headers.get(signing.SIGNATURE_HEADER) == signing.signature(self.secret, canonical)

    @staticmethod
    def _member(customer: object) -> str | None:
        if not isinstance(customer, dict) or customer.get("verified_via") != "acceptance":
            return None
        return {MEMBER_A: A, MEMBER_B: B}.get(customer.get("subject"))

    def _web_site(self, request: httpx.Request) -> httpx.Response:
        self.opened_requests.append(request)
        url = str(request.url)
        self.shop.opened.append(url)
        given = self.shop.links.get(url)
        if request.method != "GET" or given is None or request.url.host != self.shop.link_host:
            return httpx.Response(404)
        if given == "first" and self.shop.fault == REDIRECTED:
            return httpx.Response(302, headers={"Location": f"https://{OTHER}/cart"})
        if given == "first" and self.shop.fault == DEAD_LINK:
            return httpx.Response(404)
        return httpx.Response(200, content=b"<html>Your cart</html>", headers={"Set-Cookie": "cart=seen; Secure"})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.watch is not None:
            self.watch(request)
        if not request.url.path.startswith(f"{PREFIX}/"):
            return self._web_site(request)
        if not self._signed(request):
            self.refused += 1
            return httpx.Response(401)
        path = request.url.path
        if path == f"{PREFIX}/manifest":
            return httpx.Response(200, content=self.manifest)
        body = json.loads(request.content)
        self.bodies.append(body)
        action, _, name = path[len(PREFIX) + 1:].partition("/")
        role = self.roles.get(name)
        if role is None:
            return httpx.Response(404)
        member = self._member(body.get("customer"))
        if action == "preview" and role in CONTACT_ROLES:
            answer = self.shop.contact_preview(role, body["input"], body.get("contact_given") is True,
                                               body.get("address_given") is True)
        elif action == "preview":
            answer = self.shop.preview(role, body["input"], member)
        elif body["risk"] == "read":
            answer = self.shop.read(role, body["input"], member)
        else:
            answer = self.shop.send(role, body["input"], member)
        if answer.unreached is not None:
            if answer.unreached == "not_sent":
                raise httpx.ConnectError("not reached")
            return httpx.Response(_UNREACHED[answer.unreached])
        if answer.error is not None:
            written = {"status": "error", "error": {"code": answer.error, "message": "No.", "retryable": False}}
        elif action == "preview" or body["risk"] != "read":
            written = answer.data
        else:
            written = {"status": "ok", "data": answer.data}
        return httpx.Response(200, content=json.dumps(written, ensure_ascii=False).encode("utf-8"))
