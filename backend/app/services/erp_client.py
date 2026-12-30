from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, NamedTuple

from app.config import settings
from app.console import events
from app.services import phone
from app.services.api_client import ApiClientError, JsonApiClient

# The VPS runs on UTC and the shop does not. Between midnight and 8am local time
# `date.today()` would date an order to yesterday, which is what the customer and
# the salesperson both see on screen. Malaysia has no daylight saving, so a fixed
# offset is exact rather than an approximation.
MALAYSIA_TIME = timezone(timedelta(hours=8))

# A customer asking about stock wants the two or three products they mean, not a
# catalogue page. Keeping the result small also keeps the console readable.
DEFAULT_RESULT_LIMIT = 5
# The most erp_os gives on one page of products.
MAX_PAGE_SIZE = 100
# And of stock rows.
MAX_MATRIX_PAGE_SIZE = 200
# How far a whole list is read: far past the demo's three pages, short of forever.
MAX_PAGES = 30
# A search of more words than this is a sentence, and each word is a request.
MAX_SEARCH_WORDS = 6

# Orders taken over WhatsApp ship from the main branch unless the caller names
# another warehouse -- erp_get_inventory hands the model real warehouse ids, so
# it can pick the branch that actually has the stock.
DEFAULT_WAREHOUSE_ID = 1

# Written onto the delivery order so that a row created from a chat is
# distinguishable from one a warehouse clerk keyed in, on the screen the customer
# is being shown.
WHATSAPP_SHIPPING_METHOD = "WhatsApp order"

# Every trade account this bot opens is coded with it, and the cleanup deletes
# by it. erp_os caps a customer code at 32 characters; a number and a stamp fit
# inside that with room to spare -- "WA-60173948123-2609051423" is 25. The seed
# customers the demo is shown against are coded otherwise, which is what keeps
# them out of the cleanup's way.
CUSTOMER_CODE_PREFIX = "WA-"

# erp_os caps the sales order's shipping address at 500 characters
# (`schemas/sales_order.py:68`). Longer is a 422 that loses the whole order, so
# the length is checked before the write rather than discovered after it.
MAX_SHIPPING_ADDRESS_CHARS = 500

# The only two invoice states erp_os will credit against
# (`services/credit_note.py:128-302`). A bill LHDN has not validated yet is not
# something there is anything to refund, and a rejected or cancelled one was
# never a bill -- a return raised against either is refused at the far end.
CREDITABLE_INVOICE = ("VALIDATED", "FINAL")

# erp_os has five reason codes and this is the one that means the goods came
# back (`enums.py:82-87`). It is also the one that puts them back into stock,
# which is what makes a return a return rather than a discount. Why the customer
# sent them back goes in `reason_description` beside it, in their own words.
CREDIT_NOTE_REASON = "RETURN"
# erp_os caps that description (`schemas/credit_note.py:19-34`). Same reasoning
# as the shipping address above: cut it here, where the text is, rather than
# lose the whole refund to a 422.
MAX_CREDIT_REASON_CHARS = 500


def _words(phrase: str) -> list[str]:
    """What to look for one at a time once the phrase itself found nothing; none for one word or a sentence."""
    words = list(dict.fromkeys(str(phrase).lower().split()))
    return words if 1 < len(words) <= MAX_SEARCH_WORDS else []


def _has_all(words: list[str], *fields: object) -> bool:
    text = " ".join(str(field or "") for field in fields).lower()
    return all(word in text for word in words)


class SkuMatches(NamedTuple):
    """One page of matching products, and how many the ERP found in all.

    `total` is the ERP's own count over the whole catalogue, so it can be
    larger than `items` -- that gap is the thing worth carrying: it is the
    difference between "we stock these five" and "here are five of eight".

    `searched` is the one word the ERP was asked for them by, when the phrase as
    it stood found nothing: its stock can be read by that word in one request.
    """

    items: list[dict]
    total: int
    searched: str = ""


def _is_the_same_document(found: str, wanted: str) -> bool:
    """Two document numbers written the same way, allowing for how they were typed.

    Deliberately no looser than that: this decides which order gets shipped, and
    a substring rule here would let SO-2026-0042 select SO-2026-00420.
    """
    return str(found).strip().casefold() == wanted.strip().casefold()


def _outstanding(line: dict) -> Decimal:
    """How much of an order line has not shipped yet.

    Quantities arrive as DECIMAL strings ("3.0000"), and erp_os rejects a
    shipment larger than what is left, so the arithmetic is done exactly rather
    than through float.
    """
    try:
        ordered = Decimal(str(line.get("qty_ordered", 0)))
        shipped = Decimal(str(line.get("qty_shipped", 0)))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(0)
    return ordered - shipped


# The failure drill (task 27.1). Armed from the director's console, it makes the
# next ERP request fail as if the ERP could not be reached, once, and then
# disarms itself. Broken here rather than in the tools so that every ERP tool
# answers with its own failure path -- the one a real outage would take -- and
# the demo shows what actually happens, not a rehearsed stand-in for it.
#
# Process-global and not persisted, for the tools switch's reason: a restart
# comes back with the ERP working, which is the safe way round.
_fault_drill_lock = threading.Lock()
_fault_drill_armed = False


def fault_drill_armed() -> bool:
    return _fault_drill_armed


def set_fault_drill(armed: bool) -> bool:
    global _fault_drill_armed
    with _fault_drill_lock:
        _fault_drill_armed = armed
        return _fault_drill_armed


def _fire_fault_drill() -> bool:
    """Disarm and say whether it was armed, in one step.

    Under the lock because replies run in a threadpool: two conversations
    calling the ERP in the same instant must not both be the "next" call.
    """
    global _fault_drill_armed
    with _fault_drill_lock:
        fired, _fault_drill_armed = _fault_drill_armed, False
    return fired


class ErpClient(JsonApiClient):
    """erp_os over its own REST routes.

    Deliberately not straight to MySQL: writes have to go through the business
    logic or the back office fills up with rows the ERP itself considers invalid,
    and reads should see exactly what the screen behind us is showing.
    """

    def __init__(self) -> None:
        super().__init__(
            name="erp",
            base_url=settings.erp_base_url,
            email=settings.erp_email,
            password=settings.erp_password,
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        if _fire_fault_drill():
            events.emit(type=events.FAULT_DRILL, status="fired")
            # Before any connection is attempted, so it truly never reached the
            # ERP and a write reports "not placed" rather than "being checked".
            raise ApiClientError(f"{self.name} api: {method} {path} failed: failure drill")
        return super()._request(method, path, **kwargs)

    def search_skus(self, keyword: str, *, limit: int = DEFAULT_RESULT_LIMIT) -> SkuMatches:
        """Products matching a name or code fragment, and how many matched in all.

        The count used to be thrown away with the rest of the envelope, and that
        is the whole reason for this shape: a page of five out of eight looks
        exactly like a shop that stocks five, so the bot told customers it had
        shown them everything.
        """
        found = self._skus_with(keyword, limit)
        words = _words(keyword)
        if found.items or not words:
            return found
        # erp_os looks for the phrase as it stands, so "Dutch Lady milk" misses
        # "Dutch Lady UHT Full Cream Milk 1L". The rarest word's products, less those
        # without the others.
        pages = {word: self._skus_with(word, MAX_PAGE_SIZE) for word in words}
        rarest = min(pages, key=lambda word: pages[word].total)
        items = [
            sku
            for sku in pages[rarest].items
            if _has_all(words, sku.get("code"), sku.get("name"), sku.get("barcode"))
        ]
        return SkuMatches(items=items[:limit], total=len(items), searched=rarest)

    def _skus_with(self, phrase: str, limit: int) -> SkuMatches:
        payload = self.get("/api/skus", params={"search": phrase, "page_size": limit})
        items = payload.get("items", [])
        # A missing count falls back to what did arrive rather than to zero:
        # claiming "0 matches" while holding five of them is the one answer that
        # is certainly wrong.
        try:
            total = int(payload.get("total"))
        except (TypeError, ValueError):
            total = len(items)
        return SkuMatches(items=items, total=max(total, len(items)))

    def categories(self) -> list[dict]:
        """Every category in use, at whatever depth; each names its `parent_id`, or none."""
        return self._every("/api/categories", "items", MAX_PAGE_SIZE, is_active=True)

    def catalogue(self) -> list[dict]:
        """Every product on sale, each with `available`: how many can be sold, across branches.

        All of it, because erp_os will not say which products of a category are in
        stock: it filters by one category exactly, not by those under it, and its
        stock carries no category. A few requests for the couple of hundred it holds.
        """
        stock = {
            row.get("sku_id"): sum(float(cell.get("available") or 0) for cell in row.get("warehouses", []))
            for row in self._every("/api/inventory/branch-matrix", "rows", MAX_MATRIX_PAGE_SIZE)
        }
        return [
            {**sku, "available": stock.get(sku.get("id"), 0)}
            for sku in self._every("/api/skus", "items", MAX_PAGE_SIZE, is_active=True)
        ]

    def _every(self, path: str, field: str, page_size: int, **params: Any) -> list[dict]:
        """All the pages of a list. A page that is not full is the last."""
        found: list[dict] = []
        for page in range(1, MAX_PAGES + 1):
            rows = self.get(path, params={**params, "page": page, "page_size": page_size}).get(field, [])
            found += rows
            if len(rows) < page_size:
                return found
        # Part of it would be counted and told as the whole.
        raise ApiClientError(f"erp api: {path} runs past {MAX_PAGES} pages")

    def branch_inventory(self, sku_query: str, *, limit: int = DEFAULT_RESULT_LIMIT) -> list[dict]:
        """Stock for the matching SKUs, one row per SKU, broken down by warehouse.

        `/api/inventory/stocks` would be the more obvious route but it demands a
        warehouse_id, and a customer asking "got stock or not" means across the
        whole shop. The matrix answers that in one call.
        """
        payload = self.get(
            "/api/inventory/branch-matrix",
            params={"sku_query": sku_query, "page_size": limit},
        )
        rows = payload.get("rows", [])
        words = _words(sku_query)
        if rows or not words:
            return rows
        # The same phrase rule as the catalogue's.
        pages = [
            self.get(
                "/api/inventory/branch-matrix", params={"sku_query": word, "page_size": MAX_MATRIX_PAGE_SIZE}
            ).get("rows", [])
            for word in words
        ]
        rows = [
            row for row in min(pages, key=len) if _has_all(words, row.get("sku_code"), row.get("sku_name"))
        ]
        return rows[:limit]

    def sku(self, sku_id: int) -> dict:
        """One product, including the fields an order line needs."""
        return self.get(f"/api/skus/{sku_id}")

    def find_customers(self, term: str, *, limit: int = DEFAULT_RESULT_LIMIT) -> list[dict]:
        """Customers matching a name, code, contact person, email or phone.

        An order needs an erp_os customer id, and erp_os ids have nothing to do
        with crm_os's, so this is the only honest source of one.

        `?search=` covers code, name, contact_person and email but not phone
        (`repositories/customer.py:55-64`) -- the same gap crm_os has. The one
        identifier a WhatsApp conversation always carries is the phone number, so
        that case pages the book and matches here.
        """
        if phone.looks_like_a_phone(term):
            return self._customers_by_phone(term, limit=limit)
        return self._customers_page(search=term, page_size=limit)

    def _customers_page(
        self, *, search: str | None = None, page: int = 1, page_size: int = phone.PAGE_SIZE
    ) -> list[dict]:
        payload = self.get(
            "/api/customers",
            params={"search": search, "page": page, "page_size": page_size},
        )
        return payload.get("items", [])

    def _customers_by_phone(self, term: str, *, limit: int) -> list[dict]:
        matches: list[dict] = []
        for page in range(1, phone.MAX_SCAN_PAGES + 1):
            rows = self._customers_page(page=page)
            for row in rows:
                if phone.matches(row.get("phone", ""), term):
                    matches.append(row)
                    if len(matches) >= limit:
                        return matches
            if len(rows) < phone.PAGE_SIZE:
                break
        return matches

    def create_customer(
        self,
        *,
        code: str,
        name: str,
        phone: str,
        contact_person: str | None = None,
        is_business: bool = False,
        tin: str | None = None,
        address_line1: str | None = None,
        city: str | None = None,
        postcode: str | None = None,
    ) -> dict:
        """Open a trade account, so a walk-in can be sold to like anyone else.

        Only `code` and `name` are required by erp_os, but a record with nothing
        else on it is one a salesperson cannot act on and `find_customers` cannot
        find: its phone scan reads the `phone` column, so an account created
        without a number is invisible to the next conversation from that number.

        `customer_type` is not cosmetic. erp_os pre-validates an e-Invoice
        against LHDN's rules, and a B2B buyer with no TIN fails them where a B2C
        buyer without one passes. Someone who gave no company name is an
        individual, and saying so keeps their invoice clean.
        """
        payload: dict = {
            "code": code,
            "name": name,
            "phone": phone,
            "customer_type": "B2B" if is_business else "B2C",
        }
        # Sent only where the conversation actually produced one: an empty string
        # in the ERP reads as a field someone cleared, not one never filled in.
        for field, value in (
            ("contact_person", contact_person),
            ("tin", tin),
            ("address_line1", address_line1),
            ("city", city),
            ("postcode", postcode),
        ):
            if value:
                payload[field] = value
        return self.post("/api/customers", json=payload)

    def create_sales_order(
        self,
        *,
        customer_id: int,
        lines: list[tuple[int, float]],
        warehouse_id: int = DEFAULT_WAREHOUSE_ID,
        shipping_address: str = "",
    ) -> dict:
        """Book a DRAFT sales order for (sku_id, qty) pairs.

        erp_os wants a unit of measure, a tax rate and a price on every line; the
        caller supplies neither. That is deliberate -- see `_line`.

        The address is sent only when there is one. Sending an explicit null
        would overwrite nothing today, but it also says something the caller does
        not know: that this customer has no delivery address, rather than that
        this conversation did not mention one.
        """
        payload = {
            "customer_id": customer_id,
            "warehouse_id": warehouse_id,
            "business_date": datetime.now(MALAYSIA_TIME).date().isoformat(),
            "lines": [self._line(sku_id, qty) for sku_id, qty in lines],
        }
        if shipping_address:
            payload["shipping_address"] = shipping_address
        return self.post("/api/sales-orders", json=payload)

    def _line(self, sku_id: int, qty: float) -> dict:
        """One order line, priced from the catalogue rather than by the caller.

        The model is holding the conversation, not the price list. If it could
        pass a unit price, a customer who asked nicely for a discount would get a
        real order booked at a made-up number -- and the salesperson watching the
        console would have no way to tell that from a real promotion.
        """
        sku = self.sku(sku_id)
        return {
            "sku_id": sku_id,
            "uom_id": sku["base_uom_id"],
            "tax_rate_id": sku["tax_rate_id"],
            "qty_ordered": str(qty),
            "unit_price_excl_tax": str(sku["unit_price_excl_tax"]),
        }

    def confirm_sales_order(self, so_id: int) -> dict:
        """DRAFT -> CONFIRMED, which is the step that reserves the stock.

        Until this runs the order is a piece of paper: the warehouse screen still
        shows every unit as available and erp_os will not let it be shipped or
        invoiced.
        """
        return self.post(f"/api/sales-orders/{so_id}/confirm")

    def recent_orders(self, customer_id: int, *, limit: int = DEFAULT_RESULT_LIMIT) -> list[dict]:
        """The customer's own orders, newest first.

        erp_os sorts by business date then id, both descending
        (`repositories/sales_order.py:78`), so "newest first" is the ERP's doing
        rather than an assumption made here. Scoped to one customer for the same
        reason `sales_order_for_customer` is: this id decides whose order history
        gets read out loud in somebody's chat.
        """
        payload = self.get(
            "/api/sales-orders",
            params={"customer_id": customer_id, "page_size": limit},
        )
        return payload.get("items", [])

    def sales_order_for_customer(self, document_no: str, customer_id: int) -> dict | None:
        """The customer's own order with that number, in full, or None.

        Scoped to the customer on purpose. The order number reaches this client
        from the model, which read it out of an earlier tool result but could
        equally have made it up, and the id it resolves to decides whose stock
        moves and whose invoice is sent to this phone. Filtering the query by the
        customer erp_find_customer identified means a number the model invented
        finds nothing instead of finding somebody else's order.

        `?search=` is a LIKE on document_no and remarks, so the exact number is
        matched here rather than trusted from the query -- SO-2026-0042 also
        answers for SO-2026-00420, and only one of those is the customer's.

        Exact on the number, not on the spelling. erp_os matches case
        insensitively, so a compare stricter than the ERP's own would throw away
        a row the ERP had already found and tell the customer their order does
        not exist. The number is trimmed on the way out too, or the LIKE goes
        looking for a leading space that is not in any document number.
        """
        wanted = str(document_no).strip()
        payload = self.get(
            "/api/sales-orders",
            params={
                "search": wanted,
                "customer_id": customer_id,
                "page_size": DEFAULT_RESULT_LIMIT,
            },
        )
        row = next(
            (
                item
                for item in payload.get("items", [])
                if _is_the_same_document(item.get("document_no", ""), wanted)
            ),
            None,
        )
        return None if row is None else self.sales_order(row["id"])

    def sales_order(self, so_id: int) -> dict:
        """One order with its lines, which is what shipping and invoicing need."""
        return self.get(f"/api/sales-orders/{so_id}")

    def ship_sales_order(self, so: dict) -> dict:
        """Ship everything still outstanding on the order, in one delivery.

        erp_os will not invoice an order that has not shipped
        (`services/einvoice.py:245` wants PARTIAL_SHIPPED or FULLY_SHIPPED), and
        for a WhatsApp order paid on delivery the shipment is the step nobody is
        going to perform by hand in the middle of a conversation.
        """
        lines = [
            {"sales_order_line_id": line["id"], "qty_shipped": str(remaining)}
            for line, remaining in ((line, _outstanding(line)) for line in so.get("lines", []))
            if remaining > 0
        ]
        return self.post(
            "/api/delivery-orders",
            json={
                "sales_order_id": so["id"],
                "delivery_date": datetime.now(MALAYSIA_TIME).date().isoformat(),
                "shipping_method": WHATSAPP_SHIPPING_METHOD,
                "lines": lines,
            },
        )

    def invoice_for_order(self, so_id: int) -> dict | None:
        """The invoice already raised against an order, in full, or None.

        Asked before anything is shipped, because an order that has been billed
        before must not be billed again -- and because half the orders in the
        demo database are seeded as INVOICED with a real invoice attached
        (`erp_os/backend/scripts/seed_transactional.py:267`). A customer asking
        for one of those wants the document that exists, not a refusal.

        erp_os allows at most one invoice per sales order, so the first row is
        the row.
        """
        payload = self.get("/api/invoices", params={"sales_order_id": so_id, "page_size": 1})
        items = payload.get("items", [])
        return None if not items else self.invoice(items[0]["id"])

    def invoice(self, invoice_id: int) -> dict:
        """One invoice with its lines, which is what the PDF is drawn from."""
        return self.get(f"/api/invoices/{invoice_id}")

    def invoice_for_sales_order(self, so_id: int) -> dict:
        """The e-Invoice for a shipped order, created if it does not exist yet.

        Idempotent at the far end: erp_os returns the existing invoice rather
        than a second one, so calling this twice cannot bill the customer twice.
        """
        return self.post(f"/api/invoices/generate-from-so/{so_id}", json={})

    def create_credit_note(
        self,
        *,
        invoice_id: int,
        lines: list[tuple[int, float]],
        reason_description: str = "",
    ) -> dict:
        """Raise a credit note against an invoice, for (invoice_line_id, qty) pairs.

        The lines are the invoice's, not the order's, and they are compulsory:
        erp_os credits invoice lines (`schemas/credit_note.py:19-34`), so there
        is no "refund this order" call to make and no way to leave the lines out.

        Creating one puts the goods back into stock as well as onto paper
        (`services/credit_note.py:271`), which is the whole reason a return is
        this document rather than a note in somebody's remarks field.

        Left as a DRAFT deliberately, unlike the invoice one step upstream.
        Submitting to MyInvois is what makes an invoice the customer's own copy;
        a credit note only has to be on the screen the demo is pointing at -- and
        erp_os will not cancel one that has been submitted
        (`services/credit_note.py:379-442`), so submitting would turn every
        practice run into a document nobody can take back.
        """
        payload = {
            "invoice_id": invoice_id,
            "reason": CREDIT_NOTE_REASON,
            "business_date": datetime.now(MALAYSIA_TIME).date().isoformat(),
            "lines": [{"invoice_line_id": line_id, "qty": str(qty)} for line_id, qty in lines],
        }
        if reason_description:
            payload["reason_description"] = reason_description[:MAX_CREDIT_REASON_CHARS]
        return self.post("/api/credit-notes", json=payload)

    def submit_invoice(self, invoice_id: int) -> dict:
        """DRAFT -> VALIDATED, which is what puts an LHDN UIN on the document.

        Without it the customer receives a printout; with it they receive the
        thing Malaysian businesses have to file from August 2024 onwards.
        """
        return self.post(f"/api/invoices/{invoice_id}/submit")

    # -- cleanup -------------------------------------------------------------

    def demo_customers(self) -> list[dict]:
        """The trade accounts this bot opened, and nobody else's.

        `?search=` is an ILIKE across code, name, contact_person and email
        (`repositories/customer.py:55-64`), so it narrows the pages but cannot
        be trusted on its own: a customer named "Warehouse-9" answers it too.
        The code prefix is checked here, and that check is what decides a
        deletion.
        """
        found: list[dict] = []
        for page in range(1, phone.MAX_SCAN_PAGES + 1):
            rows = self._customers_page(search=CUSTOMER_CODE_PREFIX, page=page)
            found.extend(
                row
                for row in rows
                if str(row.get("code", "")).startswith(CUSTOMER_CODE_PREFIX)
            )
            if len(rows) < phone.PAGE_SIZE:
                break
        return found

    def delete_customer(self, customer_id: int) -> None:
        """Retire a trade account.

        A soft delete: erp_os sets `deleted_at` and clears `is_active`
        (`repositories/base.py`), which is what makes this safe to run against
        an account with orders behind it -- the documents are not orphaned, and
        both the customer list and `find_customers` filter on `deleted_at IS
        NULL`, so the account really does leave the screen.
        """
        self.delete(f"/api/customers/{customer_id}")

    def start_demo_reset(self) -> dict:
        """Ask erp_os to wipe its transactional data and reseed stock.

        The answer means "enqueued", nothing more: the route hands off to Celery
        and replies `status: queued` with `demo_reset_log_id: 0` whether or not
        a worker is alive to pick the job up (`routers/admin.py:102`). Whether
        anything happened is only visible in `demo_reset_history`, which is why
        the caller checks there rather than here.
        """
        return self.post("/api/admin/demo-reset", json={})

    def demo_reset_history(self, *, limit: int = 5) -> list[dict]:
        """Recent reset runs, newest first.

        Short by default because the table is itself in `RESET_TABLES`: a run
        truncates the log and then writes its own row back, so a successful
        reset leaves a history one row long.
        """
        return self.get("/api/admin/demo-reset/history", params={"limit": limit})


_client: ErpClient | None = None


def client() -> ErpClient:
    """One process-wide client, so the cached token is actually shared."""
    global _client
    if _client is None:
        _client = ErpClient()
    return _client


def reset() -> None:
    """Drop the cached client. For tests."""
    global _client
    _client = None
