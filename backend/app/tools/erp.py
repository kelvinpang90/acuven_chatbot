from __future__ import annotations

import json
import logging
import re
import threading
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal, TypedDict

from anthropic import beta_tool

from app.config import settings
from app.services import erp_client, invoice_pdf, notify, outbox, whatsapp, whatsapp_media
from app.services import phone as phone_service
from app.services.api_client import ApiClientError
from app.services.language import Localized
from app.services.message_lines import EDITED_MARKER
from app.services.user_store import UserProfile, user_store
from app.services.whatsapp_media import MediaError
from app.tools import local

logger = logging.getLogger(__name__)

# What a tool says when the back office is unreachable. It is phrased for the model
# to relay, not for a log: the honest answer to "got stock or not" is "I could not
# check", and a bot that says so is worth more than one that guesses.
#
# It ends in a handover (task 27.1) because nothing else is left: every fact this
# bot could give depends on the system that just failed, and a person can still
# check by other means. The failure drill exists to show exactly this sentence.
UNAVAILABLE = (
    "The ERP system could not be reached, so this could not be checked. Do not "
    "guess and do not try again. Call request_human_help, and make your reply "
    "say both things: that the system cannot be checked right now, and that a "
    "colleague will take it from here."
)
NOTHING_ON_THE_SHELVES = "The ERP system shows no category with anything in stock right now."
NOT_FOUND = (
    "No matching product found in the ERP system. Product names there are mostly "
    "English, some Malay, none Chinese. If you have not yet, search again for "
    "less: the kind of product alone, without what it is like, in English and in "
    "Malay, or the brand alone, before you tell the customer there is none. If they "
    "named a kind of goods rather than a product, such as electronics or daily "
    "necessities, call erp_browse_products instead: a kind is not in a product's name."
)
# What history keeps in place of it (`llm.KEPT_INSTEAD`): an order to search again
# is for that turn, not for every one after the customer has had their answer.
WAS_NOT_FOUND = "No matching product found in the ERP system."

# A write needs its own vocabulary. "Could not be checked" is the wrong thing to
# tell someone who is waiting to hear whether their order went in, and the two
# failures below are different enough that the customer deserves to know which
# one happened.
ORDER_FAILED = (
    "The order could not be created in the ERP system. Nothing was booked -- "
    "tell the customer their order was not placed."
)
# The write went out and no answer came back. Claiming either outcome here is a
# guess, and the two guesses are not equally cheap: told "it failed", a customer
# reorders, and now there are two real orders for one intent.
ORDER_UNKNOWN = (
    "The ERP system stopped responding while the order was being placed, so it "
    "is NOT known whether the order exists. Do not place it again. Tell the "
    "customer their order is being checked and a colleague will confirm it "
    "within a few minutes."
)
BAD_ITEMS = (
    "The order items were not in the expected shape. Each one needs a numeric "
    "sku_id from erp_search_sku and a quantity greater than zero."
)
NO_CUSTOMER = (
    "No matching customer found in the ERP system. An order needs an existing "
    "ERP customer -- do not invent a customer_id, ask the customer for the name "
    "or company the account is under."
)
ACCOUNT_FAILED = (
    "The account could not be opened in the ERP system. Nothing was created -- "
    "tell the customer a colleague will set them up and follow up shortly."
)
# Same reasoning as ORDER_UNKNOWN: a write whose answer never came back may well
# have landed, and a second attempt would open a duplicate account under a
# second code, which is worse than waiting.
ACCOUNT_UNKNOWN = (
    "The ERP system stopped responding while the account was being opened, so it "
    "is NOT known whether it exists. Do not try again. Tell the customer their "
    "account is being set up and a colleague will confirm shortly."
)
# Who the customer is, is not something the conversation can settle (task 29.2).
# Every argument a tool gets is the model repeating what was said in the chat,
# and anyone can say anyone's name or read out anyone's number -- so an account
# is found from the number the channel itself established, and from nothing else.
CANNOT_CONFIRM_IDENTITY = (
    "This conversation carries no confirmed phone number, so no customer account "
    "can be looked up or acted on -- not even one the customer names. Asking them "
    "to type their number does not help: a number given in the chat proves "
    "nothing. Answer what you can from the catalogue, take their enquiry with "
    "crm_create_lead so a colleague can call them back, or call request_human_help."
)

# The model did not get this id from erp_find_customer, because erp_find_customer
# only ever returns this caller's own accounts.
NOT_THEIR_ACCOUNT = (
    "That customer_id is not an account belonging to the person in this "
    "conversation, so nothing was read, ordered or issued. Only the accounts "
    "erp_find_customer returns can be used here -- it finds them from the number "
    "this customer is messaging from. If they are asking about somebody else's "
    "account, that is for a colleague: call request_human_help."
)


# An address is acted on: somebody drives to it. Cutting one to fit would produce
# a real-looking address that is not where the customer lives, and unlike the
# invoice PDF -- which is drawn long after anyone can be asked -- the person who
# wrote this one is still in the conversation. So ask them.
ADDRESS_TOO_LONG = (
    "That delivery address is too long to record, so nothing was ordered. Ask "
    "the customer for a shorter version -- street, city, postcode -- and place "
    "the order again. Do not shorten it yourself."
)


def _not_confirmed(document_no: str) -> str:
    """The half-done case: the order exists but holds no stock.

    Silence here would be the worst outcome of the three -- a salesperson who
    believes an order is live, and a warehouse that has not set anything aside.
    The ERP refused the confirmation for a reason it will keep refusing (usually
    not enough stock in that branch), so this does not promise it will clear on
    its own.
    """
    return (
        f"Order {document_no} was created but the ERP REFUSED to confirm it, so no "
        "stock is reserved and it cannot be shipped or invoiced. The order is "
        "sitting as a draft for a colleague to sort out -- most often this means "
        "the branch does not have enough stock. Tell the customer their order is "
        "on hold and someone will call them back."
    )


def _confirmation_unknown(document_no: str) -> str:
    """The order is real; whether the stock was reserved is not known."""
    return (
        f"Order {document_no} was created, but the ERP stopped responding before "
        "it confirmed whether the stock was reserved. Do not create the order "
        "again. Tell the customer the order is placed and a colleague is "
        "confirming the details."
    )


def _as_json(payload: list | dict) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def _prices(sku: dict) -> dict:
    """Both tax bases, each under a name that says which it is.

    Quoting one number was the bug: the ERP prices a line excluding tax and
    totals the order including it, so a bot that read out `unit_price_excl_tax`
    promised RM 299.00 and then sent an invoice for RM 328.90 -- on the very
    screen that exists to prove the back office is real. The model cannot pick
    the right number unless it is told which is which, so it gets both.
    """
    return {
        "unit_price_excl_tax": sku.get("unit_price_excl_tax"),
        "unit_price_incl_tax": sku.get("unit_price_incl_tax"),
    }


# The row id a tapped product comes back on, and the words around the list. The
# id is the whole contract with `_resolve_product_choice` in the webhook: it is
# what turns a tap into the order the customer would otherwise have to type out.
PRODUCT_ROW_PREFIX = "sku:"
PRODUCT_LIST_BUTTON = "View products"
PRODUCT_LIST_SECTION = "Products"
PRODUCT_LIST_BODY = "Tap the one you want and I'll take it from there."
CATEGORY_ROW_PREFIX = "category:"
CATEGORY_LIST_BUTTON = "View categories"
CATEGORY_LIST_SECTION = "Categories"
CATEGORY_LIST_BODY = "Tap a category to see what is in stock."

# How many products one search brings back. The ERP's own default is five, which
# is the right size for most of what it is asked, but a search is now the thing
# that fills a tappable list -- so it asks for as many as that list can carry.
# The seed catalogue has exactly five fans, which is to say the old default was
# one new fan away from silently hiding one on the demo screen.
PRODUCT_SEARCH_LIMIT = whatsapp.MAX_LIST_ROWS


def _stock_by_sku(keyword: str, searched: str = "") -> dict[int, float]:
    """How many of each matching product can actually be sold, across branches.

    A second call to the ERP, for a line of text on a list nobody has tapped
    yet -- worth it because "2 left" is the difference between a product the
    customer reads about and one they order now. It is also the only number on
    that row they cannot get from the reply.

    Failure is not the caller's problem: the list is still worth sending with
    prices alone, so an unreachable inventory route returns nothing rather than
    taking the products down with it.
    """
    try:
        # The same reach as the search itself: asked for fewer, the products at
        # the bottom of the list would be the only ones with no stock line.
        # Found word by word, they are all on the page of the word they came by.
        rows = erp_client.client().branch_inventory(
            searched or keyword, limit=erp_client.MAX_MATRIX_PAGE_SIZE if searched else PRODUCT_SEARCH_LIMIT
        )
    except ApiClientError:
        logger.warning("no stock line on the product list for %r", keyword, exc_info=True)
        return {}
    return {
        row["sku_id"]: sum(float(cell.get("available") or 0) for cell in row.get("warehouses", []))
        for row in rows
        if row.get("sku_id") is not None
    }


def _row_title(sku: dict) -> str:
    """What to call the product on its row. Empty if it cannot be called anything.

    Meta refuses a row with no title, and refuses the whole message with it, so
    a catalogue entry with neither name nor code takes the other nine products
    down unless it is left out here.
    """
    return str(sku.get("name") or sku.get("code") or "").strip()


def _row_description(sku: dict, available: float | None) -> str:
    """The second line of a product row: what it costs and whether it is there.

    The tax-inclusive price, the same one the tool tells the model to quote --
    a row that says RM 89.00 next to a reply that says RM 94.34 is the sort of
    thing the customer notices on the screen the demo is trying to sell.
    """
    price = " ".join(
        str(part) for part in (sku.get("currency"), sku.get("unit_price_incl_tax")) if part
    )
    if available is None:
        return price
    if available <= 0:
        return f"{price} · out of stock" if price else "out of stock"
    return f"{price} · {available:g} in stock" if price else f"{available:g} in stock"


def _offer_products(keyword: str, matches: erp_client.SkuMatches) -> None:
    """Put the matches behind the reply as rows the customer can tap.

    Deliberately not part of what the tool returns: the model gets the same JSON
    it always did and writes its own answer, and the list rides out behind that
    answer through the outbox. Which means the model cannot forget to offer it,
    and cannot describe it wrongly either.

    Nothing is queued for a single match -- a one-row list is a worse way of
    saying "we have it" than the sentence the model is already writing -- or on
    the web demo, which has no channel to put an interactive message on.
    """
    orderable = [sku for sku in matches.items if sku.get("id") is not None and _row_title(sku)]
    if len(orderable) < 2 or not outbox.available():
        return

    stock = _stock_by_sku(keyword, matches.searched)
    shown = orderable[: whatsapp.MAX_LIST_ROWS]
    body = PRODUCT_LIST_BODY
    if matches.total > len(shown):
        # The ERP's count, not the size of the page it sent us: the customer is
        # owed the difference between "we stock these ten" and "here are ten of
        # fourteen", and only one of those is true.
        body = (
            f"Showing {len(shown)} of {matches.total} matches -- tap one to order it, "
            "or tell me the brand or category and I'll narrow it down."
        )
    _add_product_list(shown, stock, body)


def _add_product_list(products: list[dict], stock: dict[int, float], body: str) -> None:
    # The categories were how to get here, if this turn went through them.
    outbox.withdraw(CATEGORY_LIST_SECTION)
    outbox.add(
        outbox.Choices(
            body=body,
            button=PRODUCT_LIST_BUTTON,
            section_title=PRODUCT_LIST_SECTION,
            rows=[
                whatsapp.list_row(
                    f"{PRODUCT_ROW_PREFIX}{sku['id']}",
                    _row_title(sku),
                    _row_description(sku, stock.get(sku["id"])),
                )
                for sku in products
            ],
        )
    )


@beta_tool
def erp_search_sku(keyword: str) -> str:
    """Search the ERP product catalogue by name or product code.

    Use this to find a product the customer mentions before quoting a price or
    checking stock. Returns the product code, name and unit price.

    Quote `unit_price_incl_tax`. That is the number the order total and the
    e-Invoice will carry, so quoting the other one means the bill arrives higher
    than the price the customer agreed to.

    `total_matches` is how many products matched in the whole catalogue, and
    `products` is only the first page of them. When it is the larger number, say
    so and offer to narrow the search -- never present the page as the full
    range, and never tell the customer a product does not exist on the strength
    of one page.

    Args:
        keyword: The brand, the kind of product or both, in the customer's own words
            when those are English or Malay, in English when they are Chinese, e.g.
            "earbuds" or "Sony earbuds", or a code, e.g. "SKU-00012".
    """
    try:
        matches = erp_client.client().search_skus(keyword, limit=PRODUCT_SEARCH_LIMIT)
    except ApiClientError:
        logger.exception("erp_search_sku failed for %r", keyword)
        return UNAVAILABLE

    if not matches.items:
        return NOT_FOUND

    _offer_products(keyword, matches)

    return _as_json({"total_matches": matches.total, "products": [_product(sku) for sku in matches.items]})


def _product(sku: dict) -> dict:
    """The catalogue row carries ~30 columns; the model needs the handful a customer
    would ask about, and the console screen has to stay readable."""
    return {
        "sku_id": sku.get("id"),
        "code": sku.get("code"),
        "name": sku.get("name"),
        "name_zh": sku.get("name_zh"),
        **_prices(sku),
        "currency": sku.get("currency"),
    }


class _Shelves:
    """The categories, and which of the products in stock each holds, those under it included."""

    def __init__(self, categories: list[dict], products: list[dict]) -> None:
        self.categories = {category["id"]: category for category in categories}
        self.products = [sku for sku in products if sku["available"] > 0]

    def under(self, category_id: int | None) -> list[dict]:
        """The categories directly under this one, or at the top for None, with something in stock."""
        return [
            category
            for category in self.categories.values()
            if self._parent(category) == category_id and self.stocked(category["id"])
        ]

    def _parent(self, category: dict) -> int | None:
        # One whose parent is no longer in use stands at the top rather than nowhere.
        parent = category.get("parent_id")
        return parent if parent in self.categories else None

    def stocked(self, category_id: int) -> list[dict]:
        inside = {category_id}
        grew = True
        while grew:
            more = {key for key, category in self.categories.items() if self._parent(category) in inside}
            grew = not more <= inside
            inside |= more
        return [sku for sku in self.products if sku.get("category_id") in inside]

    def named(self, wanted: str) -> dict | None:
        """The category called this in any of its names, or the only one with it in a name.

        Two of one name are told apart by which has something in stock, or not at all.
        """
        wanted = wanted.strip().casefold()
        # A tapped row says "Oral Care (number 16)" (`_resolve_product_choice`).
        numbered = re.search(r"\bnumber (\d+)\)?$", wanted)
        wanted = numbered.group(1) if numbered else wanted
        names = {
            key: [str(category.get(field) or "").casefold() for field in ("name", "name_zh", "code")] + [str(key)]
            for key, category in self.categories.items()
        }
        exact = [key for key, called in names.items() if wanted in called]
        # Not by its code or number: "1" is part of half of them.
        part = [key for key, called in names.items() if any(wanted in name for name in called[:2])]
        found = exact or part
        if len(found) > 1:
            found = [key for key in exact if self.stocked(key)]
        return self.categories[found[0]] if len(found) == 1 else None

    def described(self, category: dict) -> dict:
        return {
            "number": category["id"],
            "category": category.get("name"),
            "category_zh": category.get("name_zh"),
            "in_stock": len(self.stocked(category["id"])),
        }


def _offer_categories(shelves: _Shelves, categories: list[dict]) -> None:
    """The categories as rows to tap, as `_offer_products` does for products."""
    if len(categories) < 2 or not outbox.available():
        return
    shown = categories[: whatsapp.MAX_LIST_ROWS]
    body = CATEGORY_LIST_BODY
    if len(categories) > len(shown):
        body = f"Showing {len(shown)} of {len(categories)} categories -- tap one, or tell me what you need."
    outbox.withdraw(CATEGORY_LIST_SECTION)
    outbox.add(
        outbox.Choices(
            body=body,
            button=CATEGORY_LIST_BUTTON,
            section_title=CATEGORY_LIST_SECTION,
            rows=[
                whatsapp.list_row(
                    f"{CATEGORY_ROW_PREFIX}{category['id']}",
                    str(category.get("name") or category.get("code") or category["id"]),
                    " · ".join(
                        filter(None, [category.get("name_zh"), f"{len(shelves.stocked(category['id']))} products"])
                    ),
                )
                for category in shown
            ],
        )
    )


@beta_tool
def erp_browse_products(category: str = "", page: int = 1) -> str:
    """See what the shop sells, by category. Only products in stock are counted and listed.

    Use this when the customer asks what you have or sell, or names a kind of
    goods rather than a product ("electronics", "日用品", "snacks"). For a product
    or a brand, use erp_search_sku.

    Without a category it returns every category with the kinds of goods under
    it: do this first unless the customer named one of them, then either answer
    with the categories or call again with the one that fits what they asked for.
    With a category it returns the products in it, or the kinds under it when it
    holds too many to list.

    `in_stock` is how many different products there are in all, not units, and `products` is one page
    of them. When there are more pages, say how many there are and offer the rest.
    Quote `unit_price_incl_tax`. The customer also gets the same categories or
    products as a list to tap, so name a few rather than all of them.

    Args:
        category: A category or a kind from the list this tool returns, by its
            name or its number. Leave it out to see them all.
        page: Which page of products, from 1.
    """
    try:
        client = erp_client.client()
        shelves = _Shelves(client.categories(), client.catalogue())
    except ApiClientError:
        logger.exception("erp_browse_products failed for %r", category)
        return UNAVAILABLE

    chosen = shelves.named(category) if category.strip() else None
    stocked = shelves.stocked(chosen["id"]) if chosen else []
    if not stocked:
        top = shelves.under(None)
        if not shelves.products:
            return NOTHING_ON_THE_SHELVES
        _offer_categories(shelves, top)
        answer = {
            "categories": [
                {
                    **shelves.described(each),
                    "kinds": [shelves.described(kind) for kind in shelves.under(each["id"])],
                }
                for each in top
            ]
        }
        elsewhere = len(shelves.products) - sum(each["in_stock"] for each in answer["categories"])
        if elsewhere:
            answer["products_in_no_category"] = elsewhere
        if chosen:
            answer = {"note": f"Nothing in {chosen.get('name')} is in stock. These are what is.", **answer}
        elif category.strip():
            answer = {
                "note": "No one category is called that. These are all there are: if one fits what the customer "
                "asked for, call again with it; if none does, say so and tell them what there is.",
                **answer,
            }
        return _as_json(answer)

    kinds = shelves.under(chosen["id"])
    if (
        len(stocked) > PRODUCT_SEARCH_LIMIT
        and len(kinds) > 1
        # A product filed under the category itself would be in none of its kinds.
        and not any(sku.get("category_id") == chosen["id"] for sku in stocked)
    ):
        _offer_categories(shelves, kinds)
        return _as_json({**shelves.described(chosen), "kinds": [shelves.described(kind) for kind in kinds]})

    pages = -(-len(stocked) // PRODUCT_SEARCH_LIMIT)
    page = min(max(page, 1), pages)
    first = (page - 1) * PRODUCT_SEARCH_LIMIT
    shown = stocked[first : first + PRODUCT_SEARCH_LIMIT]
    tappable = [sku for sku in shown if sku.get("id") is not None and _row_title(sku)]
    if len(tappable) > 1 and outbox.available():
        body = PRODUCT_LIST_BODY
        if pages > 1:
            body = (
                f"Showing {first + 1}-{first + len(shown)} of {len(stocked)} in {chosen.get('name')} -- "
                "tap one to order it, or ask me for more."
            )
        _add_product_list(tappable, {sku["id"]: sku["available"] for sku in tappable}, body)
    return _as_json(
        {
            **shelves.described(chosen),
            "page": page,
            "pages": pages,
            "currency": shown[0].get("currency"),
            # Less than a search gives. A full page has to stay under what the console
            # and the history keep, or its last products are cut off in both.
            "products": [
                {
                    "sku_id": sku.get("id"),
                    "name": sku.get("name"),
                    "name_zh": sku.get("name_zh"),
                    "unit_price_incl_tax": sku.get("unit_price_incl_tax"),
                    "available": sku["available"],
                }
                for sku in shown
            ],
        }
    )


@beta_tool
def erp_get_inventory(sku: str) -> str:
    """Check live stock levels for a product, broken down by warehouse.

    Use this whenever the customer asks whether something is available or how many
    are left. "available" is what can actually be sold: on-hand minus what is
    already reserved for other orders.

    Args:
        sku: A product code or part of a product name, e.g. "SKU-00012" or "earbuds".
    """
    try:
        rows = erp_client.client().branch_inventory(sku)
    except ApiClientError:
        logger.exception("erp_get_inventory failed for %r", sku)
        return UNAVAILABLE

    if not rows:
        return NOT_FOUND

    return _as_json(
        [
            {
                "sku_id": row.get("sku_id"),
                "code": row.get("sku_code"),
                "name": row.get("sku_name"),
                "total_available": sum(
                    float(cell.get("available") or 0) for cell in row.get("warehouses", [])
                ),
                "by_warehouse": [
                    {
                        "warehouse_id": cell.get("warehouse_id"),
                        "warehouse": cell.get("warehouse_name"),
                        "available": cell.get("available"),
                    }
                    for cell in row.get("warehouses", [])
                ],
            }
            for row in rows
        ]
    )


def _accounts_of_the_caller(client: erp_client.ErpClient) -> list[dict] | None:
    """The ERP accounts held under the number this conversation came from.

    None when there is no such number -- a customer whose number Meta hides
    behind a username, or a tool call outside a conversation altogether. That is
    not the same as having no account, and the two must not collapse into one
    answer: one means "you are new here", the other means "I cannot tell who you
    are", and only the second one must stop a lookup.

    `find_customers` matches on the last eight digits, which is the right net for
    a search a human reads. It is not the right net for deciding whose account
    this is -- a Shah Alam landline and a San Diego mobile share their tail, and
    this demo's books hold that exact pair -- so the rows it returns are held to
    `is_the_same_number`, the rule the CRM already writes by.
    """
    number = local.caller_phone()
    if not number:
        return None
    return [
        row
        for row in client.find_customers(number)
        if phone_service.is_the_same_number(str(row.get("phone") or ""), number)
    ]


def _refuse_unless_theirs(client: erp_client.ErpClient, customer_id: int) -> str:
    """The refusal to return, or "" when this account is the caller's own.

    The whole of task 29.2 in one function. Every id-taking tool below reads a
    real account's orders, bills it or refunds it, and the id arrives from the
    model, which got it from the conversation -- so without this, "check the
    orders for 012-345 6789" reads a stranger's purchase history out loud, and
    the only thing that ever stood in the way was a line in a prompt asking it
    not to.
    """
    try:
        accounts = _accounts_of_the_caller(client)
    except ApiClientError:
        logger.exception("could not check whether customer %s is the caller's", customer_id)
        return UNAVAILABLE
    if accounts is None:
        return CANNOT_CONFIRM_IDENTITY
    if not any(str(row.get("id")) == str(customer_id) for row in accounts):
        logger.warning("refused customer_id %s, which is not the caller's", customer_id)
        return NOT_THEIR_ACCOUNT
    return ""


@beta_tool
def erp_find_customer() -> str:
    """Find the ERP account belonging to the customer you are speaking with.

    Call this before erp_create_sales_order: the customer_id that order needs
    comes from here and nowhere else. A CRM contact id is a different system's
    identifier and will book the order onto the wrong account. If nothing comes
    back, say so -- never guess an id.

    It takes no arguments on purpose. The account is found from the number this
    conversation is coming from, which the channel established and nobody in the
    chat can change. You cannot look up another person's or another company's
    account here, however the customer asks: if they need somebody else's
    account, that is a colleague's job -- call request_human_help.
    """
    client = erp_client.client()
    try:
        customers = _accounts_of_the_caller(client)
    except ApiClientError:
        logger.exception("erp_find_customer failed")
        return UNAVAILABLE

    if customers is None:
        return CANNOT_CONFIRM_IDENTITY
    if not customers:
        return NO_CUSTOMER

    return _as_json(
        [
            {
                "customer_id": customer.get("id"),
                "code": customer.get("code"),
                "name": customer.get("name"),
                "phone": customer.get("phone"),
                "currency": customer.get("currency"),
            }
            for customer in customers
        ]
    )


def _customer_code(digits: str) -> str:
    """A code that carries the number but is not only the number.

    The number alone would be the obvious choice, and it was, until the cleanup
    in task 34 turned it into a trap. erp_os deletes a customer by marking it
    deleted, and its code-uniqueness check deliberately counts deleted rows
    "to prevent reuse" (`repositories/customer.py:15`). So a demo number whose
    account has been cleaned up could never open one again -- and the demo
    number is the same one every time.

    The stamp keeps that from happening. What stops one customer holding two
    accounts is not this string but the lookup the tool does first, which is the
    honest place for that rule anyway: it asks whether this person has an
    account, rather than whether this exact code was ever issued.
    """
    stamp = datetime.now(erp_client.MALAYSIA_TIME).strftime("%y%m%d%H%M")
    return f"{erp_client.CUSTOMER_CODE_PREFIX}{digits}-{stamp}"


def _customer_summary(customer: dict) -> dict:
    return {
        "customer_id": customer.get("id"),
        "code": customer.get("code"),
        "name": customer.get("name"),
        "phone": customer.get("phone"),
        "currency": customer.get("currency"),
    }


@beta_tool
def erp_create_customer(
    name: str,
    company: str = "",
    tin: str = "",
    address: str = "",
    city: str = "",
    postcode: str = "",
) -> str:
    """Open an ERP trade account for a customer who does not have one yet.

    Use this when erp_find_customer finds nobody and the customer wants to place
    an order rather than leave an enquiry. It returns a customer_id that
    erp_create_sales_order and erp_generate_einvoice accept, so the order and the
    e-Invoice can be completed in this conversation instead of waiting on a
    salesperson.

    Confirm the details with the customer before calling: this creates a real
    account a salesperson will work from. Ask for a delivery address if you do
    not have one. If they gave a company name, ask for their TIN as well --
    Malaysian e-Invoicing requires a valid TIN on a business invoice, and an
    account opened without one produces an invoice LHDN flags.

    Safe to call again: an account already on file is returned rather than
    duplicated.

    The account is opened under the number this conversation is coming from, so
    there is no phone number to pass and none to ask for. You cannot open an
    account under a number the customer reads out -- if they want one in
    somebody else's name or on another number, that is a colleague's job.

    Args:
        name: The person's name.
        company: Their company name, if they are buying as a business. Leave
            empty for an individual.
        tin: Their LHDN tax identification number, if they gave one.
        address: The delivery address, street and unit.
        city: The city or town.
        postcode: The postcode.
    """
    phone = local.caller_phone()
    digits = phone_service.digits(phone)
    if not digits:
        return CANNOT_CONFIRM_IDENTITY

    client = erp_client.client()
    try:
        # Not merely idempotence: somebody who already has an account must not be
        # given a second one, which would split their orders across two records
        # and leave a salesperson looking at half a history.
        #
        # Held to `is_the_same_number` rather than to the search's own looser
        # rule, because what is being decided is whose account this conversation
        # gets handed: a near-miss here does not return a duplicate, it returns a
        # stranger's account to order and invoice against.
        existing = _accounts_of_the_caller(client)
        if existing:
            return _as_json({"already_had_an_account": True, **_customer_summary(existing[0])})

        customer = client.create_customer(
            code=_customer_code(digits),
            name=company or name,
            phone=phone,
            contact_person=name if company else None,
            is_business=bool(company),
            tin=tin or None,
            address_line1=address or None,
            city=city or None,
            postcode=postcode or None,
        )
    except ApiClientError as exc:
        logger.exception("erp_create_customer failed for %r", phone)
        return ACCOUNT_UNKNOWN if exc.may_have_landed else ACCOUNT_FAILED

    return _as_json({"created": True, **_customer_summary(customer)})


NO_ORDERS = "This customer has no orders in the ERP system."

# What the phone says half a minute after an order, with nobody having asked
# (task 19). Written in three languages for the reason every canned line in this
# project is: it is the one message in the conversation the model did not write,
# and an English sentence arriving alone in a Chinese chat reads as the seam it
# is. Sent in the one on the customer's record (task 38.1).
ORDER_PUSH = Localized(
    zh="您的订单 {order_no} 已确认，合计 {total}，我们正在为您备货。",
    en="Your order {order_no} is confirmed, total {total}. We're getting it ready now.",
    ms="Pesanan anda {order_no} telah disahkan, jumlah {total}. Kami sedang menyediakannya.",
)


@beta_tool
def erp_list_orders(customer_id: int) -> str:
    """List a customer's own orders, newest first, and where each one has got to.

    Use this whenever the customer asks about something they already ordered --
    "where is my order", "has it shipped yet", "what did I order last time". The
    status is the ERP's own word for it: CONFIRMED means the stock is set aside,
    PARTIAL_SHIPPED and FULLY_SHIPPED mean it has left the warehouse, INVOICED
    and PAID mean it has been billed.

    The customer_id must come from erp_find_customer. Never guess one: every
    integer is somebody's real account, so a guessed id reads a stranger's order
    history out loud in this chat.

    Args:
        customer_id: The ERP customer whose orders to list, as returned by
            erp_find_customer.
    """
    client = erp_client.client()
    refusal = _refuse_unless_theirs(client, customer_id)
    if refusal:
        return refusal

    try:
        orders = client.recent_orders(customer_id)
    except ApiClientError:
        logger.exception("erp_list_orders failed for customer %s", customer_id)
        return UNAVAILABLE

    if not orders:
        return NO_ORDERS

    return _as_json(
        [
            {
                "order_no": order.get("document_no"),
                "status": order.get("status"),
                "ordered_on": order.get("business_date"),
                "currency": order.get("currency"),
                "total_incl_tax": order.get("total_incl_tax"),
            }
            for order in orders
        ]
    )


def _money(currency: str, amount) -> str:
    """A total the way the customer will read it back.

    The ERP keeps four decimal places and calls the currency MYR. The bot says
    "RM 328.90" in the same breath, because that is what a price looks like in
    Malaysia -- so a push that said "MYR 986.7000" was the one line in the
    conversation that read like a database instead of like a shop. Seen on a
    real phone on 2026-09-12.
    """
    try:
        value = f"{Decimal(str(amount)).quantize(Decimal('0.01')):,}"
    except (InvalidOperation, TypeError, ValueError):
        logger.warning("could not format %r as money", amount)
        return ""
    return f"RM {value}" if str(currency or "").upper() == "MYR" else f"{currency} {value}".strip()


def _promise_an_update(order: dict) -> None:
    """Queue the "your order is confirmed" push this turn will send afterwards.

    Queued rather than sent. A tool that sent its own messages would put this one
    in front of the reply that explains the order -- and would try to send it
    from the web chat, which has no phone to buzz. `notify.available()` is how
    this tool knows which of those it is in.

    Only reached once the order is actually confirmed in the ERP, which is what
    the push says. Nothing is promised for an order that failed on the way in.
    """
    if not notify.available():
        return
    order_no = str(order.get("document_no") or "")
    total = _money(order.get("currency"), order.get("total_incl_tax"))
    if not order_no:
        return
    notify.add(
        notify.Push(
            delay_seconds=settings.push_delay_seconds,
            text=ORDER_PUSH.format(order_no=order_no, total=total).pick(
                local.customer_language()
            ),
            # For the day this fires outside the 24-hour window. The order of
            # these three is docs/whatsapp-templates.md's, not ours.
            template=notify.Template(
                notify.ORDER_CONFIRMED,
                (str(order.get("customer_name") or "there"), order_no, total),
            ),
        )
    )


# Two checks before an order goes in (DESIGN_RETAIL_CHECKS.md section 3). Both
# were left to the prompt, and a model comparison on 2026-12-29 ended a
# conversation with two orders where the customer wanted one.
NO_PRICE_TO_TELL = (
    "Nothing was booked: the ERP has no price with tax for one of these products, "
    "so the customer cannot be told what the order comes to. Call "
    "request_human_help and say a colleague will complete the order."
)
ORDER_IN_DOUBT = (
    "Nothing was booked. It is not known whether an earlier order from this "
    "conversation went in. Do not place another. If the customer is waiting to "
    "hear, say their order is being checked and call request_human_help."
)
# Its own words: handed over here, the conversation is a colleague's by the time
# the turn that is placing the order answers, and its order number is never sent.
ORDER_GOING_IN = (
    "Nothing was booked: another message of this customer's is placing their order "
    "at this moment. Do not place it again and do not call request_human_help. Say "
    "the order is going in and its number is on the way."
)
# What `UserProfile.ordered_no` holds in place of a number, from before the write
# until its answer. A process that dies in between leaves the truth behind.
IN_DOUBT = ""
# Looking for an order and claiming the place of one is a single step, and the
# conversations whose order is being written now. This process's only, which is all the turns there
# are: one worker answers them.
_claiming = threading.Lock()
_going_in: set[str | None] = set()

# What history keeps in place of it (`llm.KEPT_INSTEAD`): true of one moment only.
WAS_GOING_IN = (
    "Nothing was booked by this call: another message of this customer's was "
    "placing an order at that moment. What became of that one is in the call that "
    "placed it."
)

# An amount has sen, or the currency beside it. A bare whole number is as likely
# to be the stock, the quantity or a model number.
_NUMBER = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?")
_CURRENCY_BEFORE = re.compile(r"(?:RM|MYR|马币|令吉)\s*[:：]?\s*$", re.IGNORECASE)
# Unless it is the next number's: "Model 50 RM 25".
_CURRENCY_AFTER = re.compile(r"\s*(?:RM|MYR|ringgit|令吉|马币|元|块)(?!\s*[:：]?\s*\d)", re.IGNORECASE)
# "119.6g" in a product's name has the decimals of a price.
_MEASURE_AFTER = re.compile(
    r"\s?(?:[mk]?g|m?l|[cmk]?m|[mgt]b|k?w|m?ah|hz|oz|inch|gram|lit(?:er|re))(?![a-z])|\s?(?:[千毫]?[克升米]|公斤|英?寸)",
    re.IGNORECASE,
)



def _amounts(told: str) -> list[Decimal]:
    told = told.replace("*", "")
    return [
        Decimal(found[0].replace(",", ""))
        for found in _NUMBER.finditer(told)
        if ("." in found[0] and not _MEASURE_AFTER.match(told, found.end()))
        or _CURRENCY_BEFORE.search(told, 0, found.start())
        or _CURRENCY_AFTER.match(told, found.end())
    ]


# The customer's go-ahead is one word they are asked for (Kelvin, 2026-12-29). An
# address or a "yes" to another question was taken for it, and the order went in
# before they had settled on how many.
_ASKED_TO_CONFIRM = re.compile(
    # Asked for the word itself, or whether they confirm the order: "confirm your
    # address" is another question.
    r"(?:回[复覆答个個]|回(?=[「“\"])|[输輸]入|[发發]送|打(?=[「“\"])"
    r"|\b(?:repl(?:y|ying)|respond|answer|type|send|say|write|balas|taip|jawab|hantar|tulis)\b)"
    r"(?:(?!地址|address|alamat).){0,60}?(?:(?<![已被])(?:确认|確認)(?!地址)|(?<![a-z])(?:confirm|sahkan)(?![a-z]))"
    r"|(?<![已被])(?:确认|確認|(?<![a-z])(?:confirm|sahkan)(?![a-z]))"
    r"[^.。!！\n]{0,20}(?:下单|下單|[订訂][单單]|order|pesanan)[^.。!！\n]{0,10}[?？]",
    re.IGNORECASE | re.DOTALL,
)
_CONFIRM = re.compile(r"确认|確認|(?<![a-z])(?:co[nm]firm(?:ed)?|konfirm|sahkan)(?![a-z])", re.IGNORECASE)
# What may stand beside the word. Anything else -- a quantity, an address, "not"
# -- is something the bot has to answer first, so the question is put again.
_BESIDE_IT = re.compile(
    r"好的?|[对對]的?|是的?|嗯|可以的?|行的?|没问题|沒問題|就这样|就這樣|没错|沒錯|下单|下單|[订訂][单單]"
    r"|谢谢|謝謝|[请請]|[帮幫]我|我|要的?|[吧了啦哦啊呀哈喔]"
    r"|(?<![a-z])(?:yes|yeah|yep|yup|ok|okay|sure|i|it|the|this|my|order|please|pls|proceed|go|ahead"
    r"|thanks|thank|you|tq|thx|boss|bro|lah?|nak|je|ya|baik|betul|boleh|saya|pesanan|ini|tolong|teruskan"
    r"|terima|kasih)(?![a-z])|[\W_]",
    re.IGNORECASE,
)
# A reply asking for the word that also says any of this is about something new, not
# a reminder: a number, a change, a cancellation, where it ships from. "两个字" is
# the word itself, and "we ship once you do" is no news.
_SAYS_MORE = re.compile(
    r"\d|[两兩二三四五六七八九十]\s?(?:[个個](?!字)|[副台件盒双雙只隻套条條支份对對])"
    r"|取消|作[废廢]|不要|退[货貨]|再加|改成|改[为為]|[换換]|[仓倉]|分店|[从從][^，。,.\n]{0,12}[发發]"
    r"|cancel|change|instead|switch|branch|warehouse|ship(?:ped|ping)? from|void|batal|tukar|ubah|cawangan|gudang|hantar dari",
    re.IGNORECASE,
)
# The question each conversation's last order was confirmed in answer to. One
# answer is one order: a turn that has just placed it still has the same "confirm"
# in front of it. In memory, because only that turn can use it twice.
_answered: dict[str | None, int] = {}


CONFIRM_WORDS = "确认, Confirm or Sahkan"


def _only_a_yes(said: str) -> bool:
    return not re.search(r"[?？👎❌]", said) and not _BESIDE_IT.sub("", said)


def _confirmed(said: str) -> bool:
    return bool(_CONFIRM.search(said)) and _only_a_yes(_CONFIRM.sub(" ", said))


def _said_since(profile: UserProfile) -> str:
    """All the customer has said since the bot's last reply: a change it never answered counts."""
    said = []
    for message in reversed(profile.history):
        if message.role != "user":
            break
        said.append(message.content.removeprefix(EDITED_MARKER))
    return "\n".join(reversed(said))


def _question(profile: UserProfile) -> int:
    """The bot's last reply, told from the same words said earlier by what came before it."""
    upto = list(profile.history)
    while upto and upto[-1].role == "user":
        upto.pop()
    return hash(tuple((message.role, message.content) for message in upto[-3:]))


def _last_told(profile: UserProfile | None, earlier: str | None = None) -> str:
    """The last reply the customer has read; what the model is writing now is not one yet.

    A reply that only asks for the word again, and says nothing new, stands for the
    question it repeats, as long as the customer had answered that with a bare yes:
    nothing has changed since the total. Read by itself it had none, and a customer
    who then sent the word was asked for it a second time.

    The number of the order placed earlier is no news in one either: the question
    it repeats has to have named it.
    """
    history = list(profile.history) if profile is not None else []
    while history and history[-1].role == "user":
        history.pop()
    while history:
        told = history.pop().content
        answers = []
        while history and history[-1].role == "user":
            answers.append(history.pop().content)
        news = re.sub(re.escape(earlier), "", told, flags=re.IGNORECASE) if earlier else told
        reminder = _ASKED_TO_CONFIRM.search(told) and not _SAYS_MORE.search(news)
        if not (reminder and answers and all(_only_a_yes(answer) for answer in answers)):
            return told
    return ""


def _total(client: erp_client.ErpClient, lines: list[tuple[int, float]]) -> Decimal | None:
    """What the lines come to with tax, or None when one has no such price."""
    total = Decimal(0)
    for sku_id, qty in lines:
        price = Decimal(str(client.sku(sku_id).get("unit_price_incl_tax") or 0))
        if price <= 0:
            return None
        total += price * Decimal(str(qty))
    return total


def _unconfirmed(
    total: Decimal, lines: list[tuple[int, float]], profile: UserProfile, earlier: str | None
) -> str | None:
    """Why the order waits, or None once its total was told and the customer confirmed it."""
    told = _last_told(profile, earlier)
    # A sen a unit, for a price rounded before it was multiplied.
    slack = Decimal("0.01") * max(Decimal(1), sum(Decimal(str(qty)) for _, qty in lines))
    # The largest one named: the price of one unit is there too, and is not what
    # they agreed to pay for three.
    if (
        abs(max(_amounts(told), default=Decimal(0)) - total) <= slack
        and _ASKED_TO_CONFIRM.search(told)
        and _confirmed(_said_since(profile))
    ):
        return None
    return (
        "Nothing was booked: the customer has not confirmed this order yet. Tell them what "
        f"they are ordering and that it comes to {_money('MYR', total)} with tax, and ask them "
        f"to reply with one word if they confirm the order: {CONFIRM_WORDS}, in their "
        "language. Ask nothing else in that message, and name no larger amount. Call this again once they have replied "
        "with that word; a yes, an address or a new quantity is not it."
    )


def _doubt(profile: UserProfile) -> str:
    return ORDER_GOING_IN if profile.conversation_id in _going_in else ORDER_IN_DOUBT


def _ordered_already(order_no: str, total: Decimal) -> str:
    """The total goes into the question, or "as well" would be refused for want of it."""
    return (
        f"Nothing was booked: order {order_no} was placed in this conversation already. Ask "
        "the customer whether they want these items as well as that order, or want that "
        f"order changed. Name {order_no} and say in the same message that these come to {_money('MYR', total)} "
        f"with tax, name no larger amount, and say that to order them as well they reply with "
        f"one word: {CONFIRM_WORDS}, in their language. Once they have: call this again with in_addition_to set to "
        f'"{order_no}". Changed: orders cannot be changed or cancelled from here, so call '
        "request_human_help."
    )


def _order_on_record(profile: UserProfile) -> str | None:
    """The order this conversation has placed, `IN_DOUBT`, or None for none.

    Read off the record on file rather than the copy in hand, when there is one:
    two messages sent together are answered at once, each turn with a copy read
    before the other's order went in, or was refused.
    """
    record = user_store.get(profile.key_id) or profile
    return record.ordered_no if record.ordered_in == profile.conversation_id else None


def _record_order(profile: UserProfile, order_no: str | None) -> None:
    """On the copy in hand, which is saved with the turn, and on the record on file now."""
    for record in (user_store.get(profile.key_id), profile):
        if record is None:
            continue
        record.ordered_no = order_no
        record.ordered_in = profile.conversation_id if order_no is not None else None
        if record is not profile:
            user_store.save(record, only_if_present=True)


class OrderLine(TypedDict):
    """One line of a sales order. Price and tax come from the catalogue."""

    sku_id: int
    quantity: float


@beta_tool
def erp_create_sales_order(
    customer_id: int,
    items: list[OrderLine],
    warehouse_id: int = erp_client.DEFAULT_WAREHOUSE_ID,
    shipping_address: str = "",
    in_addition_to: str = "",
) -> str:
    """Create a real sales order in the ERP and confirm it, reserving the stock.

    This writes to the live back office, so only call it once the customer has
    confirmed the order. Check stock with erp_get_inventory first. Prices are
    taken from the catalogue, never from the conversation.

    Your last message to the customer has to have told them what they are
    ordering and the total of this very order, tax included, with no larger
    amount beside it (an earlier order, a limit), and asked them to
    reply with one word if they confirm it: 确认, Confirm or Sahkan, in their
    language. Their reply has to be that word; nothing is booked otherwise. A
    yes, an address or a changed quantity is not a confirmation: ask again, with
    whatever changed.

    The customer_id must come from erp_find_customer. Never guess one and never
    reuse an id from the CRM: every integer is some real customer's account, so a
    guess bills a stranger and nobody notices.

    Args:
        customer_id: The ERP customer this order belongs to, as returned by
            erp_find_customer. Every integer is somebody's real account, so a
            guessed one silently bills a stranger -- if erp_find_customer found
            nobody, do not call this tool.
        items: The products being ordered, each with a sku_id from erp_search_sku
            and a quantity.
        warehouse_id: The branch to ship from, as returned by erp_get_inventory.
            Defaults to the main warehouse.
        shipping_address: Where the goods are to be delivered, in the customer's
            own words, if they gave one in this conversation. Pass it whenever
            they did -- otherwise the order carries no address and nobody knows
            where it goes. Never invent one and never reuse an address from
            another conversation; leave it empty if they did not say.
        in_addition_to: Leave it empty. Only when this conversation has placed an
            order already and the customer wants these items as well as that one,
            in their own words or by confirming a message of yours that said so:
            the number of that order.
    """
    try:
        lines = [(int(item["sku_id"]), float(item["quantity"])) for item in items]
    except (KeyError, TypeError, ValueError):
        logger.warning("erp_create_sales_order got unusable items: %r", items)
        return BAD_ITEMS

    # An empty order and a zero quantity both come back from erp_os as a 422 the
    # model cannot act on. Say what is wrong while we still know.
    if not lines or any(qty <= 0 for _, qty in lines):
        return BAD_ITEMS

    address = str(shipping_address or "").strip()
    if len(address) > erp_client.MAX_SHIPPING_ADDRESS_CHARS:
        logger.warning("erp_create_sales_order got a %d character address", len(address))
        return ADDRESS_TOO_LONG

    client = erp_client.client()
    refusal = _refuse_unless_theirs(client, customer_id)
    if refusal:
        return refusal

    profile = local.customer()
    # Ahead of the prices: a catalogue that cannot be read must not have this say
    # "not placed" of an order that may be.
    if _order_on_record(profile) == IN_DOUBT:
        return _doubt(profile)
    try:
        total = _total(client, lines)
    except ApiClientError:
        # A read: whatever became of it, nothing was booked.
        logger.exception("could not price an order for customer %s", customer_id)
        return ORDER_FAILED
    if total is None:
        return NO_PRICE_TO_TELL

    with _claiming:
        earlier = _order_on_record(profile)
        as_well = str(in_addition_to or "").strip().upper()
        if earlier == IN_DOUBT:
            return _doubt(profile)
        if earlier and (
            as_well != earlier.upper()
            or _answered.get(profile.conversation_id) == _question(profile)
            # What they confirmed has to have told them of the other order: one
            # who meant to change it would find they had bought twice.
            or earlier.upper() not in _last_told(profile, earlier).upper()
        ):
            return _ordered_already(earlier, total)
        unconfirmed = _unconfirmed(total, lines, profile, earlier)
        if unconfirmed:
            return unconfirmed
        _record_order(profile, IN_DOUBT)
        _going_in.add(profile.conversation_id)

    try:
        order = client.create_sales_order(
            customer_id=customer_id,
            lines=lines,
            warehouse_id=warehouse_id,
            shipping_address=address,
        )
    except ApiClientError as exc:
        logger.exception("erp_create_sales_order failed for customer %s", customer_id)
        # "It failed" and "I do not know" are different instructions to the person
        # on the other end: one of them makes them order again.
        if not exc.may_have_landed:
            _record_order(profile, earlier)
        return ORDER_UNKNOWN if exc.may_have_landed else ORDER_FAILED
    except KeyError:
        # A product without the fields a line needs, found before anything was sent.
        logger.exception("could not write an order line for customer %s", customer_id)
        _record_order(profile, earlier)
        return ORDER_FAILED
    else:
        document_no = order.get("document_no", "")
        _answered[profile.conversation_id] = _question(profile)
        _record_order(profile, document_no)
    finally:
        _going_in.discard(profile.conversation_id)

    try:
        order = client.confirm_sales_order(order["id"])
    except (ApiClientError, KeyError) as exc:
        logger.exception("confirming sales order %s failed", document_no)
        unknown = isinstance(exc, ApiClientError) and exc.may_have_landed
        return _confirmation_unknown(document_no) if unknown else _not_confirmed(document_no)

    _promise_an_update(order)

    return _as_json(
        {
            "order_no": order.get("document_no"),
            "status": order.get("status"),
            "customer": order.get("customer_name"),
            "warehouse": order.get("warehouse_name"),
            # What erp_os stored, not what we sent it. Reading back our own
            # argument would report an address recorded whether or not it was.
            "shipping_address": order.get("shipping_address"),
            "currency": order.get("currency"),
            "total_incl_tax": order.get("total_incl_tax"),
            "lines": [
                {
                    "code": line.get("sku_code"),
                    "name": line.get("sku_name"),
                    "qty": line.get("qty_ordered"),
                    "unit_price_excl_tax": line.get("unit_price_excl_tax"),
                    "line_total_incl_tax": line.get("line_total_incl_tax"),
                }
                for line in order.get("lines", [])
            ],
        }
    )


# The statuses a first invoice can be raised from. erp_os also has INVOICED and
# PAID, and those are deliberately absent: an order in one of them has an invoice
# already, which is found before this tuple is consulted.
INVOICEABLE = ("CONFIRMED", "PARTIAL_SHIPPED", "FULLY_SHIPPED")
SHIPPED = "FULLY_SHIPPED"
INVOICE_DRAFT = "DRAFT"

PDF_MIME = "application/pdf"

# An invoice in one of these is not a bill any more: LHDN threw it out, or
# somebody in the office withdrew it. Sending one as the customer's copy would be
# handing them a document the ERP no longer stands behind.
VOID_INVOICE = ("REJECTED", "CANCELLED")

NO_SUCH_ORDER = (
    "No order with that number belongs to this customer, so no invoice was "
    "issued. Use the order number erp_create_sales_order returned and the "
    "customer_id from erp_find_customer -- do not guess either."
)
# Every step below is guarded by the state it reads first, so calling this tool
# again cannot ship twice, invoice twice or submit twice. That is why there is one
# failure message here and not the certain/uncertain pair the order and lead tools
# carry: the distinction those two draw exists to stop a retry duplicating a
# write, and here a retry cannot.
INVOICE_FAILED = (
    "The invoice could not be issued. The customer's order itself is unaffected "
    "-- it is still placed. Trying once more is safe. If it fails again, tell "
    "the customer their invoice will follow shortly and a colleague will send it."
)
# The invoice exists in the ERP by this point. Saying it failed would be untrue
# and would send the model back to issue another one.
PDF_NOT_SENT = (
    "The invoice was issued but the PDF could not be delivered in this chat. Give "
    "the customer the invoice number and total in your reply, and say the "
    "document will follow."
)


def _void_invoice(order_no: str, status: str) -> str:
    """An invoice that exists and is not a bill."""
    return (
        f"The invoice for order {order_no} was {status.lower()} and is no longer "
        "valid, so it must not be sent. Do not raise a new one -- tell the "
        "customer a colleague will sort their invoice out and call them back."
    )


def _not_invoiceable(order_no: str, status: str) -> str:
    """An order that is not in a state anybody can bill for.

    Only reached with no invoice already on file, which is what rules out the
    reading that would otherwise be tempting here: an order marked INVOICED whose
    invoice cannot be found is not an order to bill again.
    """
    if status == "CANCELLED":
        return (
            f"Order {order_no} was cancelled, so there is nothing to invoice. Tell "
            "the customer the order is not active and offer to place a new one."
        )
    if status == "DRAFT":
        return (
            f"Order {order_no} has not been confirmed yet, so it cannot be "
            "invoiced. Confirm the order with the customer first."
        )
    return (
        f"Order {order_no} is marked {status} but no invoice could be found for "
        "it. Do not raise a new one -- tell the customer a colleague will send "
        "them their invoice."
    )


def _worth_invoicing(client: erp_client.ErpClient, so: dict) -> bool:
    """Put the order's stock out of the door, unless it already went.

    erp_os refuses to invoice an order that has not shipped, and on a WhatsApp
    order there is nobody in the warehouse to key a delivery note in mid
    conversation. Returns False when the shipment could not be made -- most often
    the branch running out between the order and the invoice.
    """
    if so.get("status") == SHIPPED:
        return True
    try:
        client.ship_sales_order(so)
    except ApiClientError as exc:
        logger.exception("could not ship order %s", so.get("document_no"))
        # A shipment that went out unanswered may well have landed, and the
        # invoice call is what settles it: it succeeds if the stock moved and
        # refuses if it did not. Giving up here would leave that unresolved.
        return bool(exc.may_have_landed)
    return True


def _validated(client: erp_client.ErpClient, invoice: dict) -> dict:
    """The invoice with an LHDN UIN on it, if MyInvois will give us one.

    A DRAFT is still a real invoice and still worth sending; failing the whole
    tool because the tax portal was slow would take a document away from the
    customer over a line of small print.
    """
    if invoice.get("status") != INVOICE_DRAFT:
        return invoice
    try:
        return client.submit_invoice(invoice["id"])
    except (ApiClientError, KeyError):
        logger.exception("could not submit invoice %s to MyInvois", invoice.get("document_no"))
        return invoice


def _deliver(invoice: dict, order_no: str) -> bool:
    """Render the invoice, hand it to Meta, and queue it behind the reply."""
    if not outbox.available():
        # The web demo has no channel to put a document on. Better to say so than
        # to let the bot promise a PDF that was never going anywhere.
        return False
    filename = invoice_pdf.filename_for(invoice)
    try:
        media_id = whatsapp_media.upload_media(invoice_pdf.render(invoice), PDF_MIME, filename)
    except MediaError:
        logger.exception("could not upload the invoice PDF for order %s", order_no)
        return False
    return outbox.add(
        outbox.Attachment(
            media_id=media_id,
            filename=filename,
            caption=f"e-Invoice {invoice.get('document_no', '')} for order {order_no}",
        )
    )


@beta_tool
def erp_generate_einvoice(order_no: str, customer_id: int) -> str:
    """Issue the LHDN e-Invoice for an order and send the PDF to the customer.

    Call this after erp_create_sales_order, once the customer has their order
    number. It ships the order in the ERP, issues the e-Invoice against it,
    submits it to MyInvois for validation, and sends the PDF into this chat. The
    customer receives the document as a file they can open and keep.

    Safe to call again if it fails: nothing is shipped, invoiced or submitted
    twice.

    Args:
        order_no: The order number to bill, exactly as erp_create_sales_order
            returned it, e.g. "SO-2026-0042".
        customer_id: The ERP customer the order belongs to, from
            erp_find_customer. The order is looked up under this customer, so a
            wrong id finds nothing rather than invoicing somebody else's order.
    """
    client = erp_client.client()
    refusal = _refuse_unless_theirs(client, customer_id)
    if refusal:
        return refusal

    try:
        order = client.sales_order_for_customer(order_no, customer_id)
        if order is None:
            return NO_SUCH_ORDER
        # From here on the ERP's spelling of the number, not the model's: it is
        # what the customer sees on the document and quotes back on the phone.
        order_no = order.get("document_no") or order_no
        # Asked before a thing is shipped: an order billed once is not billed
        # again, whether that was a minute ago on a call that failed on its way
        # out or six months ago by somebody in the office.
        invoice = client.invoice_for_order(order["id"])
    except (ApiClientError, KeyError):
        logger.exception("could not look up order %r for customer %s", order_no, customer_id)
        return UNAVAILABLE

    if invoice is not None and invoice.get("status") in VOID_INVOICE:
        return _void_invoice(order_no, str(invoice.get("status")))

    if invoice is None:
        if order.get("status") not in INVOICEABLE:
            return _not_invoiceable(order_no, str(order.get("status")))
        if not _worth_invoicing(client, order):
            return INVOICE_FAILED
        try:
            invoice = client.invoice_for_sales_order(order["id"])
        except (ApiClientError, KeyError):
            logger.exception("could not issue the invoice for order %s", order_no)
            return INVOICE_FAILED

    invoice = _validated(client, invoice)
    delivered = _deliver(invoice, order_no)

    return _as_json(
        {
            "invoice_no": invoice.get("document_no"),
            "order_no": order_no,
            "status": invoice.get("status"),
            "lhdn_uin": invoice.get("uin"),
            "currency": invoice.get("currency"),
            "total_incl_tax": invoice.get("total_incl_tax"),
            "pdf_sent": delivered,
            **({} if delivered else {"note": PDF_NOT_SENT}),
        }
    )


# -- returns (task 16) ---------------------------------------------------------
#
# The last two steps of scene 2a: the customer photographs something that came
# back broken, and the bot has to find which of their orders it was on and raise
# the refund note against it. Both are harder than they read, for the same
# reason -- erp_os indexes neither orders nor invoices by product.

# How many of the customer's orders a returns enquiry opens. The ERP cannot
# search orders by product (`repositories/sales_order.py:43-83` filters on
# document number and remarks, never on the lines), so every candidate order is
# fetched and read here. One HTTP call each is what puts a ceiling on this
# number, not taste.
ORDERS_SEARCHED_FOR_SKU = 10
# Enough to ask "which of these?" and stop. Somebody who has bought the same
# thing five times is asking about a recent one.
MAX_SKU_ORDER_MATCHES = 3
# A one-character product name matches most catalogues. Below this the answer
# would be "your first order", dressed up as a search result.
MIN_SKU_QUERY_CHARS = 2

NO_ORDER_WITH_THAT_SKU = (
    "None of this customer's recent orders contain a product by that name. What "
    "they do contain is below, by the catalogue's names: if the customer means one "
    "of these in other words or another language, that is the one, so go on with "
    "it. A different brand or model from the one they named is not it: ask. If it "
    "could be more than one, ask which. If it is none of them, ask "
    "roughly when they bought it and tell them a colleague will dig further back. "
    "Do not tell them they never bought it."
)
NO_SUCH_ORDER_TO_CREDIT = (
    "No order with that number belongs to this customer, so nothing was "
    "refunded. Use the order number erp_find_order_by_sku returned and the "
    "customer_id from erp_find_customer -- do not guess either."
)
# Deliberately not the pair the order tool carries. A refund that may or may not
# have been raised is the one case where trying again is the wrong instinct:
# erp_os will refuse a second credit for goods already credited, and a model
# that "helpfully" retries with a smaller quantity would get one through.
CREDIT_UNKNOWN = (
    "The refund note may or may not have been raised -- the ERP did not answer. "
    "Do not try again. Tell the customer their return is recorded and a "
    "colleague will confirm the refund today."
)
CREDIT_FAILED = (
    "The refund note could not be raised. One reason this happens is that those "
    "goods have already been credited. Do not retry with a different quantity "
    "to get it through -- tell the customer a colleague will check the return "
    "and come back to them."
)
BAD_RETURN_QUANTITY = (
    "That is more of the item than the customer was invoiced for, so no refund "
    "note was raised. Check how many are actually coming back and call this "
    "again with that number."
)

# The policy customers are told (`bots/data/retail.json`, "returns"): within
# seven days of delivery, unused, in its original packaging.
RETURN_DAYS = 7
# The slowest delivery the shop quotes, seven business days, in calendar days.
# erp_os records when an order shipped and never when it arrived, so this is what
# a misremembered arrival is caught by.
LONGEST_DELIVERY_DAYS = 11

RETURN_QUESTIONS = {
    "received_on": "the day it arrived",
    "unused": "whether it has been used",
    "original_packaging": "whether they still have the original packaging",
}
RETURN_DATE_WRONG = (
    "No refund note was raised: that arrival date cannot be right -- it is before "
    "the order was shipped, after today, or not a date. Check the day it arrived "
    "with the customer and call this again. If they are sure of the same day, call "
    "request_human_help: part of the order may have been sent earlier."
)


def _return_needs_a_person(why: str) -> str:
    return (
        f"No refund note was raised: {why}, so a colleague has to decide this one. "
        "Call request_human_help and tell the customer a colleague will look at "
        "their return. Do not tell them the return is refused, and do not call "
        "this again with different answers."
    )


def _today() -> date:
    return datetime.now(erp_client.MALAYSIA_TIME).date()


def _day(value: object) -> date | None:
    """The day in an ERP date or moment, or in one the model wrote; None if there is none."""
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return None


def _shipped_day(order: dict) -> date | None:
    """The shop's own day the order left; erp_os keeps the moment in UTC and does not say so."""
    try:
        moment = datetime.fromisoformat(str(order.get("fully_shipped_at") or ""))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(erp_client.MALAYSIA_TIME).date()


def _not_returnable(
    order: dict, invoice: dict, received_on: str, unused: str, original_packaging: str
) -> str | None:
    """Why no refund note is raised for these goods yet, or None when one is.

    What already settles it comes before what is still to be asked, so nobody
    answers three questions to be handed to a colleague anyway.
    """
    today = _today()
    shipped = _shipped_day(order)
    # Part shipped: no moment on the order, but erp_os invoices only what has shipped.
    left_by = shipped or _day(invoice.get("business_date"))
    if left_by is None or today - left_by > timedelta(days=LONGEST_DELIVERY_DAYS + RETURN_DAYS):
        return _return_needs_a_person("the order was shipped too long ago")
    if unused == "no":
        return _return_needs_a_person("the item has been used")
    if original_packaging == "no":
        return _return_needs_a_person("the original packaging is gone")

    if str(received_on or "").strip():
        received = _day(received_on)
        earliest = shipped or _day(order.get("business_date"))
        if received is None or received > today or (earliest and received < earliest):
            return RETURN_DATE_WRONG
        if today - received > timedelta(days=RETURN_DAYS):
            return _return_needs_a_person(f"it arrived more than {RETURN_DAYS} days ago")

    answers = {
        "received_on": str(received_on or "").strip(),
        "unused": unused == "yes",
        "original_packaging": original_packaging == "yes",
    }
    missing = [RETURN_QUESTIONS[name] for name, answered in answers.items() if not answered]
    if missing:
        return (
            f"No refund note was raised yet. Ask the customer {' and '.join(missing)}, "
            "then call this again. Do not fill in an answer they have not given."
        )
    return None


def _matches_sku(line: dict, wanted: str) -> bool:
    """Is this order or invoice line the product the customer means?

    Two spellings arrive here from the model and both are honest: the code it
    read off `erp_search_sku` ("SKU-ELE-0001"), and the words the customer used
    ("sony earbuds"). The code is matched whole, because a code is either this
    product or somebody else's. The name is matched on every word being present,
    which finds "Sony WF-C710N Wireless Earbuds" from either spelling without
    also matching every Sony product in the order once more was said.
    """
    query = " ".join(str(wanted or "").lower().split())
    if len(query) < MIN_SKU_QUERY_CHARS:
        return False
    if query == str(line.get("sku_code") or "").strip().lower():
        return True
    name = str(line.get("sku_name") or "").lower()
    return all(word in name for word in query.split())


def _nothing_billed(order_no: str) -> str:
    return (
        f"Order {order_no} has not been invoiced, so there is nothing to credit "
        "against it. Tell the customer the return is noted and a colleague will "
        "sort the refund out -- do not quote them a refund amount."
    )


def _not_creditable(order_no: str, invoice_no: str, status: str) -> str:
    """A bill that exists and cannot be refunded against.

    erp_os credits VALIDATED and FINAL invoices only
    (`services/credit_note.py:128-302`), which splits into two quite different
    things to tell a customer: one is a document still on its way through LHDN,
    the other is not a bill at all.
    """
    if status in VOID_INVOICE:
        return (
            f"Invoice {invoice_no} for order {order_no} was {status.lower()} and "
            "is not a valid bill, so nothing can be credited against it. Do not "
            "raise anything -- tell the customer a colleague will sort this out "
            "and call them back."
        )
    return (
        f"Invoice {invoice_no} for order {order_no} is still {status} and cannot "
        "be credited until LHDN has validated it. Tell the customer their return "
        "is accepted and the refund note follows once the invoice clears, which "
        "is usually the same day."
    )


def _no_warehouse_to_return_to(order_no: str, invoice_no: str) -> str:
    """A bill in a state no return can be booked against.

    erp_os will not credit an invoice with no warehouse on it, because a return
    puts stock back somewhere (`services/credit_note.py:128-302`). Found on the
    live demo ERP on 2026-09-11: every seeded invoice is like this, and only the
    ones this bot raised itself through erp_generate_einvoice carry a branch. It
    reads as an ERP quirk and it is one -- but without this check it reaches the
    customer as "that has already been refunded", which is a different and
    untrue thing to be told.
    """
    return (
        f"Invoice {invoice_no} for order {order_no} has no branch recorded on "
        "it, so the ERP cannot book the goods back in and no refund note can be "
        "raised against it. Tell the customer the return is accepted and a "
        "colleague will process the refund by hand."
    )


def _not_on_the_invoice(order_no: str, sku: str) -> str:
    return (
        f"Order {order_no} was not invoiced for '{sku}', so there is nothing to "
        "credit. Check which product the customer means, or which order it was "
        "on, with erp_find_order_by_sku."
    )


@beta_tool
def erp_find_order_by_sku(customer_id: int, sku: str) -> str:
    """Find which of this customer's own orders contained a given product.

    Use this when a customer wants to return, replace or ask about something
    they already bought and you need the order it came on -- "this arrived
    cracked", "when did I buy this one". Pass the product code from
    erp_search_sku where you have one, otherwise the product name in the
    customer's own words.

    Only this customer's most recent orders are searched, newest first. When no
    product goes by that name you are given what those orders do contain: look
    there for what the customer means before you say anything is missing. Nothing
    there means nothing recently, which is not the same as never bought -- say so
    that way.

    The customer_id must come from erp_find_customer. Never guess one: every
    integer is somebody's real account, and a guessed id reads a stranger's
    purchase history out loud in this chat.

    Args:
        customer_id: The ERP customer whose orders to search, as returned by
            erp_find_customer.
        sku: The product to look for -- the code from erp_search_sku, e.g.
            "SKU-ELE-0001", or the name the customer used, e.g. "sony earbuds".
    """
    client = erp_client.client()
    refusal = _refuse_unless_theirs(client, customer_id)
    if refusal:
        return refusal

    try:
        orders = client.recent_orders(customer_id, limit=ORDERS_SEARCHED_FOR_SKU)
    except ApiClientError:
        logger.exception("erp_find_order_by_sku failed for customer %s", customer_id)
        return UNAVAILABLE

    if not orders:
        return NO_ORDERS

    matches = []
    contents = []
    for order in orders:
        try:
            detail = client.sales_order(order["id"])
        except (ApiClientError, KeyError):
            # Not skipped. A half-read search reported as "no such order" tells a
            # customer they never bought the thing in their hand, which is the
            # one answer this tool must never give by accident.
            logger.exception("could not read order %s while searching for a sku", order.get("id"))
            return UNAVAILABLE

        line = next((row for row in detail.get("lines", []) if _matches_sku(row, sku)), None)
        if line is None:
            contents.append(
                {
                    "order_no": detail.get("document_no"),
                    "status": detail.get("status"),
                    "ordered_on": detail.get("business_date"),
                    "items": [
                        {"code": row.get("sku_code"), "name": row.get("sku_name"), "qty": row.get("qty_ordered")}
                        for row in detail.get("lines", [])
                    ],
                }
            )
            continue
        matches.append(
            {
                "order_no": detail.get("document_no"),
                "status": detail.get("status"),
                "ordered_on": detail.get("business_date"),
                "currency": detail.get("currency"),
                "item": {
                    "code": line.get("sku_code"),
                    "name": line.get("sku_name"),
                    "qty": line.get("qty_ordered"),
                    "line_total_incl_tax": line.get("line_total_incl_tax"),
                },
            }
        )
        if len(matches) >= MAX_SKU_ORDER_MATCHES:
            break

    return _as_json(matches) if matches else f"{NO_ORDER_WITH_THAT_SKU}\n{_as_json(contents)}"


@beta_tool
def erp_create_credit_note(
    order_no: str,
    customer_id: int,
    sku: str,
    reason: str = "",
    quantity: float = 0,
    received_on: str = "",
    unused: Literal["yes", "no", "not said"] = "not said",
    original_packaging: Literal["yes", "no", "not said"] = "not said",
) -> str:
    """Raise the refund note for goods a customer is sending back.

    This writes to the live back office and puts the goods back into stock, so
    only call it once the customer has said what is wrong and what they are
    returning. Find the order with erp_find_order_by_sku first.

    The shop takes goods back within 7 days of delivery, unused and in their
    original packaging. This checks that and raises nothing until the customer
    has answered all three, so ask before calling. What falls outside is a
    colleague's to decide.

    What it creates is the credit note against the invoice -- the document the
    accounts office refunds from. It is not the money arriving in their account,
    so tell the customer their refund has been raised and will be processed,
    never that they have been refunded.

    Only call this once. If it fails, do not call it again with different
    numbers: say a colleague will confirm the refund.

    Args:
        order_no: The order the goods came on, exactly as erp_find_order_by_sku
            returned it, e.g. "SO-2026-0042".
        customer_id: The ERP customer that order belongs to, from
            erp_find_customer. The order is looked up under this customer, so a
            wrong id finds nothing rather than refunding somebody else.
        sku: Which product is coming back -- the code from erp_search_sku or the
            name the customer used. One product per call.
        reason: Why it is coming back, in the customer's own words, e.g.
            "case arrived cracked". It is written onto the refund note, which is
            what the office reads when they look at it. Leave it empty rather
            than inventing a reason they did not give.
        quantity: How many units are coming back. Leave it out to credit the
            whole quantity that was invoiced, which is what a customer returning
            "it" means.
        received_on: The day the goods arrived, as the customer said it, written
            YYYY-MM-DD. Leave it empty if they have not said -- the order date is
            not the arrival date.
        unused: "yes" or "no" as the customer said it. Damaged on arrival and not
            used since is unused. "not said" until they have told you.
        original_packaging: Whether they still have it, the same way.
    """
    client = erp_client.client()
    refusal = _refuse_unless_theirs(client, customer_id)
    if refusal:
        return refusal

    try:
        order = client.sales_order_for_customer(order_no, customer_id)
        if order is None:
            return NO_SUCH_ORDER_TO_CREDIT
        # From here on the ERP's spelling of the number, not the model's.
        order_no = order.get("document_no") or order_no
        invoice = client.invoice_for_order(order["id"])
    except (ApiClientError, KeyError):
        logger.exception("could not look up order %r for customer %s", order_no, customer_id)
        return UNAVAILABLE

    if invoice is None:
        return _nothing_billed(order_no)
    status = str(invoice.get("status"))
    invoice_no = str(invoice.get("document_no"))
    if status not in erp_client.CREDITABLE_INVOICE:
        return _not_creditable(order_no, invoice_no, status)
    if not invoice.get("warehouse_id"):
        return _no_warehouse_to_return_to(order_no, invoice_no)

    line = next((row for row in invoice.get("lines", []) if _matches_sku(row, sku)), None)
    if line is None:
        return _not_on_the_invoice(order_no, sku)

    refusal = _not_returnable(order, invoice, received_on, unused, original_packaging)
    if refusal:
        return refusal

    try:
        invoiced = float(line.get("qty") or 0)
        coming_back = invoiced if float(quantity) <= 0 else float(quantity)
    except (TypeError, ValueError):
        logger.warning("erp_create_credit_note got an unusable quantity: %r", quantity)
        return BAD_RETURN_QUANTITY

    # The ERP has the last word here -- what is left creditable is the invoiced
    # quantity less whatever earlier credit notes already took, which is not
    # visible from this side. This catches the obvious case while the customer
    # is still reading, rather than after a round trip.
    if coming_back <= 0 or coming_back > invoiced:
        return BAD_RETURN_QUANTITY

    try:
        note = client.create_credit_note(
            invoice_id=invoice["id"],
            lines=[(line["id"], coming_back)],
            reason_description=str(reason or "").strip(),
        )
    except (ApiClientError, KeyError) as exc:
        logger.exception("could not credit order %s for customer %s", order_no, customer_id)
        unknown = isinstance(exc, ApiClientError) and exc.may_have_landed
        return CREDIT_UNKNOWN if unknown else CREDIT_FAILED

    return _as_json(
        {
            "credit_note_no": note.get("document_no"),
            "status": note.get("status"),
            "order_no": order_no,
            "invoice_no": invoice.get("document_no"),
            "currency": note.get("currency"),
            "total_incl_tax": note.get("total_incl_tax"),
            "item": {
                "code": line.get("sku_code"),
                "name": line.get("sku_name"),
                "qty_returned": coming_back,
            },
        }
    )


TOOLS = [
    erp_browse_products,
    erp_search_sku,
    erp_get_inventory,
    erp_find_customer,
    erp_create_customer,
    erp_list_orders,
    erp_create_sales_order,
    erp_generate_einvoice,
    erp_find_order_by_sku,
    erp_create_credit_note,
]
