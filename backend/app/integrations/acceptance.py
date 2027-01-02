"""Accepting a business system's packs: the checks the program runs (CHAT-TASK-204, 205, 212 and 240).

DESIGN_CAPABILITY_PACKS.md 6.1 and 13.6. Pure: no database, no network, no
clock; nothing calls this yet.

`accept` takes the manifest, the packs to check (ready, by 13.1), two
functions, `read` and `preview`, and for the orders and refunds packs the test
`Members`. Each function takes a role, an input and who asks (`A`, `B` or None
for no one) and answers a `Reply`: the data, an error code, or not reached and
why, with the seconds it took. There is no function that sends a write, so
none is ever sent: a refund is only ever previewed.

Without both test members and their orders, checks 6 to 8 are `unverified`,
never passed. The members' ids and orders are only used to ask; no result, no
message and no `repr` holds them, nor an amount the other side wrote.

Every answer is checked by app.integrations.answers before it is looked at,
and never has its restricted goods taken out: the run sees what the business
system said. Each pack's result is its checks, in the order they ran, each
`passed`, `failed`, `unverified` or `slow` (check 9 only), with a code when not
passed and parameters that are only numbers, places and fixed words: never a
name, a `ref` or anything else the other side wrote.

All the packs of one run ask at most MAX_CALLS times together. At that the run
stops: the check on its way and every later one that still has to ask fail
`too_many_calls`, check 9 is said from the calls made. A pack whose first call
is not reached asks nothing more.

The delivery and ordering packs (CHAT-TASK-212, DESIGN_MORE_PACKS.md 12.5) run
after the first three, checks 10 to 12 and 13 to 15, each with check 9. They
take more, all with defaults so that a call for the first three is as before:
the operator's `Places`, the hosts registered, `now` and `open_link`. Still no
network and no clock here: `now` is asked each time a link comes back, and
`open_link` opens one and says `OPENED`, `NOT_OPENED` or `ELSEWHERE`; neither
is a call to count, nor its time check 9's. Checking the ordering pack without
them is a mistake of the program, and raises. Check 11 of a shop delivering
everywhere is `not_applicable`, a result that leaves the pack's as it is. No
result holds a place, a link, a host or a product.

The enquiry, quotes and service packs (CHAT-TASK-240, DESIGN_CONTACT_FORM.md 6
and 12.11) run last, checks 16 to 18, each with check 9. They are only ever
previewed, asked by no one, through `contact_preview`, a function more that
takes the role, the input and whether contact details and an address were
filled in; checking one of them without it is a mistake of the program, and
raises. Nothing of a customer's contact details is ever sent: there are none.
The input is only `topic` and `details`, fixed English saying it is a test,
cut to the manifest's most. Check 18 asks nothing: it is whether the operator
said, in `preview_tested`, that the business system has its own test that a
preview keeps nothing; a pack not said is `unverified`. A pack said that is
not checked this run is refused before anything is asked.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app.integrations import answers, packs
from app.integrations.manifest import Manifest

# Who asks: test member a, test member b; None is no one.
A = "a"
B = "b"

PASSED = packs.PASSED
FAILED = packs.FAILED
UNVERIFIED = packs.UNVERIFIED
SLOW = "slow"
# Check 11 only, of a shop delivering everywhere: neither passed nor not (12.5).
NOT_APPLICABLE = "not_applicable"

MAX_CALLS = 2000
SLOW_SECONDS = 3.0
# A category with no more in stock than this is read to its last page; a larger one only in four pages.
FULL_READ = 100
PICKS = 30
SEARCH_PAGES = 3
QUERY_CHARS = 100
# Searched for in check 4: no shop has it.
NOTHING = "zqxvj acceptance nothing"

# The contract's error codes (SUPPORT_CONTRACT_V1.md 4.2); any other is said as OTHER.
ERRORS = ("INVALID_INPUT", "NOT_FOUND", "NOT_ALLOWED", "CUSTOMER_REQUIRED", "VERIFY_FAILED", "CONFLICT",
          "UNAVAILABLE")
OTHER = "other"
NOT_FOUND = "NOT_FOUND"
CUSTOMER_REQUIRED = "CUSTOMER_REQUIRED"
INVALID_INPUT = "INVALID_INPUT"
# A preview may say no to a's order without being wrong: past the time to refund, or already asked (13.6).
REFUSED = ("NOT_ALLOWED", "CONFLICT")
# Not reached, as app.integrations.client says it.
UNREACHED = ("not_sent", "signature_refused", "no_capability", "unsure")

# The codes, all of them (13.6).
BAD_ANSWER = "bad_answer"
ERROR_ANSWER = "error_answer"
UNREACHABLE = "unreachable"
NOT_REACHED = "not_reached"
TOO_MANY_CALLS = "too_many_calls"
DUPLICATES = "duplicates"
COUNT_MISMATCH = "count_mismatch"
FORBIDDEN_GOODS = "forbidden_goods"
INCOMPLETE = "incomplete"
ITEM_WRONG = "item_wrong"
SEARCH_MISSED = "search_missed"
NO_SUGGESTIONS = "no_suggestions"
UNCATEGORISED = "uncategorised"
NO_STOCK = "no_stock"
NO_TEST_MEMBERS = "no_test_members"
IDENTITY_NOT_ASKED = "identity_not_asked"
OWN_ORDER_MISSING = "own_order_missing"
OTHER_ORDER_MISSING = "other_order_missing"
OTHER_ORDER_SEEN = "other_order_seen"
WRONG_ERROR = "wrong_error"
NEEDS_ORDERS = "needs_orders"
NEEDS_REFUND = "needs_refund"
PREVIEW_REFUSED = "preview_refused"
REQUEST_CREATED = "request_created"
SLOW_CODE = "slow"
# DESIGN_MORE_PACKS.md 12.5's; check 11's `not_applicable` has its result's name as its code, as `slow` does.
NO_PLACES = "no_places"
NOT_SERVED = "not_served"
SERVED = "served"
NEEDS_CATALOG = "needs_catalog"
NO_LINK = "no_link"
LINK_HOST = "link_host"
LINK_NOT_OPENED = "link_not_opened"
LINK_EXPIRY = "link_expiry"
LINK_GIVEN = "link_given"
# DESIGN_CONTACT_FORM.md 12.11's only one: check 18 not said.
PREVIEW_UNTESTED = "preview_untested"
CODES = (BAD_ANSWER, ERROR_ANSWER, UNREACHABLE, NOT_REACHED, TOO_MANY_CALLS, DUPLICATES, COUNT_MISMATCH,
         FORBIDDEN_GOODS, INCOMPLETE, ITEM_WRONG, SEARCH_MISSED, NO_SUGGESTIONS, UNCATEGORISED, NO_STOCK,
         NO_TEST_MEMBERS, IDENTITY_NOT_ASKED, OWN_ORDER_MISSING, OTHER_ORDER_MISSING, OTHER_ORDER_SEEN,
         WRONG_ERROR, NEEDS_ORDERS, NEEDS_REFUND, PREVIEW_REFUSED, REQUEST_CREATED, SLOW_CODE,
         NO_PLACES, NOT_SERVED, SERVED, NEEDS_CATALOG, NO_LINK, LINK_HOST, LINK_NOT_OPENED, LINK_EXPIRY, LINK_GIVEN,
         NOT_APPLICABLE, PREVIEW_UNTESTED)

# What `wrong_error` found when it was no error: an empty answer, or one with something in it; check 12's
# quote; check 17's answer, by its status.
EMPTY = "empty"
ANSWERED = "answer"
OK = "ok"
READY = "ready"

# Each pack's checks, in the order they run.
CATALOG_CHECKS = ("2", "2b", "3", "4", "5", "2a", "9")
ORDERS_CHECKS = ("6", "7", "9")
REFUNDS_CHECKS = ("6", "7", "8", "9")
DELIVERY_CHECKS = ("10", "11", "12", "9")
ORDERING_CHECKS = ("13", "14", "15", "9")
CONTACT_CHECKS = ("16", "17", "18", "9")

# The enquiry, quotes and service packs, each with its one role (DESIGN_CONTACT_FORM.md 6).
CONTACT_PACKS = tuple(packs.ROLES[role].pack for role in packs.CONTACT_ROLES)
CONTACT_ROLE = {packs.ROLES[role].pack: role for role in packs.CONTACT_ROLES}
NO_ADDRESS, OPTIONAL_ADDRESS, REQUIRED_ADDRESS = packs.ADDRESS_RULES
# What a contact role is sent (12.11): fixed English saying it is a test, cut to the manifest's most.
CONTACT_INPUT = (
    ("topic", "Acceptance test, please ignore"),
    ("details", "This is a test of Acuven Support's acceptance run, only previewed: nothing is to be done, and no "
                "customer's contact details are in it."),
)

DELIVERY_QUOTE = answers.DELIVERY_QUOTE
ORDERING_LINK = answers.ORDERING_LINK
# Check 13 judges this many products, of at most PICKS tried; check 14 asks for TOO_MANY of the first given a
# link, more than the contract's 9,999; check 15 for a product no one has.
LINK_PICKS = 3
TOO_MANY = 999_999
NO_ITEM = "ACCEPTANCE-NONE"
# A link lasts at most 7 days, give or take 5 minutes of clocks apart.
LINK_DAYS = timedelta(days=7)
LINK_SLACK = timedelta(minutes=5)
MOMENT = "%Y-%m-%dT%H:%M:%SZ"
# A cart link's reasons (SUPPORT_CONTRACT_V1.md 12.8) that check 13 looks at.
OUT_OF_STOCK = "out_of_stock"
NOT_SOLD_HERE = "not_sold_here"
# What checks 14 and 15 take as said no: these reasons, the first the one expected, or these errors.
TOO_MANY_REFUSED = (("too_many", OUT_OF_STOCK), (INVALID_INPUT,))
NO_ITEM_REFUSED = (("unknown_item",), (INVALID_INPUT, NOT_FOUND))
# Each product's first wrong, in this order; the check says the first of them any product had.
LINK_ORDER = (BAD_ANSWER, ERROR_ANSWER, UNREACHABLE, NO_LINK, LINK_HOST, LINK_NOT_OPENED, LINK_EXPIRY)
COUNTED = (NO_LINK, LINK_HOST, LINK_NOT_OPENED, LINK_EXPIRY)

# What opening a link came to.
OPENED = "opened"
NOT_OPENED = "not_opened"
ELSEWHERE = "elsewhere"
OPENINGS = (OPENED, NOT_OPENED, ELSEWHERE)

BROWSE = answers.CATALOG_BROWSE
SEARCH = answers.CATALOG_SEARCH
ITEM = answers.CATALOG_ITEM
ORDERS_LIST = answers.ORDERS_LIST
ORDERS_STATUS = answers.ORDERS_STATUS
REFUNDS_REQUEST = packs.REFUNDS_REQUEST
REFUNDS_STATUS = answers.REFUNDS_STATUS

# Test member a's order is in the first pages of their orders.
LIST_PAGES = 5
# Asked for as a refund request no one has (13.6).
NO_REFUND = "ACCEPTANCE-NONE"
# A ready preview's `summary` (SUPPORT_CONTRACT_V1.md 4.0).
SUMMARY_CHARS = 500


@dataclass(frozen=True)
class Reply:
    """What a `read` or `preview` came to: `data` of an `ok`, an `error` code, or `unreached` (one of UNREACHED)."""

    data: Any = field(default=None, repr=False)
    error: str | None = None
    unreached: str | None = None
    seconds: float = 0.0


Ask = Callable[[str, dict, "str | None"], Reply]
# A contact role's preview, by no one: the role, the input, and whether contact details and an address were given.
ContactAsk = Callable[[str, dict, bool, bool], Reply]


@dataclass(frozen=True)
class Check:
    """One check's result: its number in 6.1 (or `2b`), the result, a code when not passed, and its numbers."""

    check: str
    result: str
    code: str | None = None
    params: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        written: dict[str, Any] = {"check": self.check, "result": self.result}
        if self.code is not None:
            written["code"] = self.code
        written["params"] = dict(self.params)
        return written


@dataclass(frozen=True)
class PackRun:
    """A pack's result: `failed` with one check failed, else `unverified` with one unverified, else `passed`."""

    pack: str
    result: str
    checks: tuple[Check, ...]

    def as_list(self) -> list[dict]:
        return [check.as_dict() for check in self.checks]


@dataclass(frozen=True)
class Members:
    """Test members a and b (6.1): each one's customer id and one order's `ref`. None of it is ever written out."""

    a_customer: str | None = field(default=None, repr=False)
    a_order: str | None = field(default=None, repr=False)
    b_customer: str | None = field(default=None, repr=False)
    b_order: str | None = field(default=None, repr=False)

    @property
    def given(self) -> bool:
        return all(isinstance(value, str) and value
                   for value in (self.a_customer, self.a_order, self.b_customer, self.b_order))


@dataclass(frozen=True)
class Places:
    """The places of checks 10 and 11 (12.5), each a `delivery.quote`'s `state`, `postcode` and `country` as the
    operator gave them; None for not given. `everywhere` is "delivered everywhere": there is no place not
    delivered to, and check 11 is not applicable. None of it is ever written out."""

    served: Mapping[str, str] | None = field(default=None, repr=False)
    unserved: Mapping[str, str] | None = field(default=None, repr=False)
    everywhere: bool = False


# Opens a link, given the hosts registered, and says one of OPENINGS.
OpenLink = Callable[[str, "tuple[str, ...]"], str]


def accept(manifest: Manifest, to_check: Iterable[str], read: Ask, preview: Ask,
           members: Members | None = None, *, places: Places | None = None,
           link_hosts: Iterable[str] | None = None, now: Callable[[], datetime] | None = None,
           open_link: OpenLink | None = None, contact_preview: ContactAsk | None = None,
           preview_tested: Iterable[str] = ()) -> tuple[PackRun, ...]:
    """Each pack asked for, in app.integrations.packs' order, with its checks; never sends a write.

    Test members a and b that are one member, or have one order, are refused
    before anything is asked; so is a place not delivered to beside
    "everywhere", the ordering pack without `now` or `open_link`, a contact
    pack without `contact_preview`, and a pack in `preview_tested` that is not
    a contact pack checked this run.
    """
    to_check = set(to_check)
    for pack in to_check:
        if pack not in packs.PACKS:
            raise ValueError("not a pack")
    tested = set(preview_tested)
    if tested - (to_check & set(CONTACT_PACKS)):
        raise ValueError("said to test its previews: a pack that is not a contact pack checked this run")
    if to_check & set(CONTACT_PACKS) and contact_preview is None:
        raise ValueError("checking the enquiry, quotes or service pack needs a way to preview its role")
    given = members if members is not None and members.given else None
    if given is not None and (given.a_customer == given.b_customer or given.a_order == given.b_order):
        raise ValueError("test members a and b must be two members, each with an order of their own")
    if places is not None and places.everywhere and places.unserved is not None:
        raise ValueError("a place not delivered to cannot be given for a shop delivering everywhere")
    if packs.ORDERING in to_check and (now is None or open_link is None):
        raise ValueError("checking the ordering pack needs the time now and a way to open a link")
    hosts = tuple(link_hosts or ())
    judged = {result.pack: result.ready for result in packs.judge(manifest)}
    run = {
        packs.CATALOG: lambda ask: _catalog(manifest, ask),
        # The refunds pack's checks 7 and 8 read orders by orders.status.
        packs.ORDERS: lambda ask: _orders(ask, given),
        packs.REFUNDS: lambda ask: _refunds(ask, given, judged.get(packs.ORDERS, False)),
        packs.DELIVERY: lambda ask: _delivery(ask, places),
        # Ready by 13.1 whether it runs this time or not.
        packs.ORDERING: lambda ask: _ordering(ask, judged.get(packs.CATALOG, False), hosts, now, open_link),
        **{pack: (lambda ask, pack=pack: _contact(manifest, pack, ask, pack in tested)) for pack in CONTACT_PACKS},
    }
    calls = _Calls()
    return tuple(run[pack](_Asker(read, preview, calls, contact_preview)) for pack in packs.PACKS if pack in to_check)


def pick(groups: Iterable[Iterable[Any]], key: Callable[[Any], str] = lambda entry: entry["ref"],
         count: int = PICKS) -> list[Any]:
    """Up to `count` entries, one from each group in turn: each group's first not taken, round after round.

    The same groups in the same order always give the same entries; an entry
    whose key was taken already, from this group or another, is passed over.
    """
    queues = [list(group) for group in groups]
    taken: list[Any] = []
    seen: set[str] = set()
    while len(taken) < count:
        took = False
        for queue in queues:
            while queue and key(queue[0]) in seen:
                queue.pop(0)
            if not queue:
                continue
            entry = queue.pop(0)
            seen.add(key(entry))
            taken.append(entry)
            took = True
            if len(taken) == count:
                break
        if not took:
            break
    return taken


# -- asking ------------------------------------------------------------------------


class _Stop(Exception):
    """The check cannot go on: why, with its parameters."""

    def __init__(self, code: str, **params: Any) -> None:
        super().__init__(code)
        self.code = code
        self.params = params


class _Calls:
    """The calls of the whole run, every pack's."""

    def __init__(self) -> None:
        self.made = 0


class _Asker:
    """One pack's calls, reads and previews alike: counts them, keeps the slowest and every forbidden entry seen,
    and stops when it must."""

    def __init__(self, read: Ask, preview: Ask, calls: _Calls, contact_preview: ContactAsk | None = None) -> None:
        self.read = read
        self.previewing = preview
        self.contact_previewing = contact_preview
        self.calls = calls
        self.made = 0
        self.slowest = 0.0
        self.not_reached = False
        self.forbidden: set[tuple[str, str]] = set()

    def __call__(self, role: str, input: dict, member: str | None = None) -> Reply:
        return self._ask(self.read, role, input, member)

    def preview(self, role: str, input: dict, member: str | None = None) -> Reply:
        return self._ask(self.previewing, role, input, member)

    def contact(self, role: str, input: dict, contact_given: bool, address_given: bool) -> Reply:
        """A contact role previewed by no one, saying whether contact details and an address were given."""
        given = self.contact_previewing
        return self._ask(lambda asked, sent, _member: given(asked, sent, contact_given, address_given),
                         role, input, None)

    def _ask(self, ask: Ask, role: str, input: dict, member: str | None) -> Reply:
        if self.not_reached:
            raise _Stop(NOT_REACHED)
        if self.calls.made >= MAX_CALLS:
            raise _Stop(TOO_MANY_CALLS)
        self.calls.made += 1
        first = self.made == 0
        self.made += 1
        reply = ask(role, input, member)
        self.slowest = max(self.slowest, reply.seconds)
        if reply.unreached is not None:
            # The first call not reached: nothing else of this pack is asked.
            self.not_reached = first
            raise _Stop(UNREACHABLE, kind=reply.unreached)
        return reply

    def answer(self, role: str, input: dict, member: str | None = None) -> dict | None:
        """The checked data of an answer that should be there; an error or a bad one stops the check.

        None only for an orders or refunds role's empty answer: "none".
        """
        reply = self(role, input, member)
        if reply.error is not None:
            raise _Stop(ERROR_ANSWER, error=_error(reply.error))
        return self.checked(role, reply, input)

    def checked(self, role: str, reply: Reply, input: dict) -> dict | None:
        checked = answers.check_answer(role, reply.data, input)
        if not checked.ok:
            raise _Stop(BAD_ANSWER, where=checked.problem.split(": ", 1)[0])
        if checked.data is not None:
            self._look(checked.data)
        return checked.data

    def _look(self, data: dict) -> None:
        # Before anything is taken out: products, categories, their next level and suggestions alike.
        entries = [*data.get("items", ()), *data.get("suggestions", ())] if "kind" in data else [data]
        for entry in entries:
            for each in (entry, *entry.get("children", ())):
                if each.get("restricted") in answers.FORBIDDEN:
                    kind = "category" if "available_items" in each else "product"
                    self.forbidden.add((kind, each["ref"]))


def _error(code: str) -> str:
    return code if code in ERRORS else OTHER


class _Judge:
    """The first thing found wrong in a check; its parameters may still be counting."""

    def __init__(self) -> None:
        self.code: str | None = None
        self.params: dict = {}

    def fail(self, code: str, params: dict) -> None:
        if self.code is None:
            self.code, self.params = code, params


Verdict = tuple[str, "str | None", dict]


def _passed(**params: Any) -> Verdict:
    return PASSED, None, params


def _failed(code: str, **params: Any) -> Verdict:
    return FAILED, code, params


def _unverified(code: str) -> Verdict:
    return UNVERIFIED, code, {}


def _run(number: str, ask: _Asker, body: Callable[[_Judge], Verdict]) -> Check:
    if ask.not_reached:
        return Check(number, FAILED, NOT_REACHED)
    judge = _Judge()
    try:
        verdict = body(judge)
    except _Stop as stop:
        judge.fail(stop.code, stop.params)
        verdict = None
    if judge.code is not None:
        return Check(number, FAILED, judge.code, dict(judge.params))
    return Check(number, *verdict)


def _result(checks: Iterable[Check]) -> str:
    results = {check.result for check in checks}
    if FAILED in results:
        return FAILED
    return UNVERIFIED if UNVERIFIED in results else PASSED


def _slow(number: str, ask: _Asker) -> Check:
    if ask.not_reached:
        return Check(number, UNVERIFIED, NOT_REACHED)
    seconds = round(ask.slowest, 3)
    if ask.slowest > SLOW_SECONDS:
        return Check(number, SLOW, SLOW_CODE, {"seconds": seconds})
    return Check(number, PASSED, params={"seconds": seconds})


# -- the catalog pack --------------------------------------------------------------


@dataclass
class _Shelf:
    """What check 2 read: the categories, top ones each followed by its next level, and the products by category."""

    listing: list[dict] | None = None
    # In stock: the top categories' `available_items` and `uncategorised` added up.
    stock: int = 0
    uncategorised: int = 0
    # By category `ref`: (product, the category's `ref`, page) in the order read.
    products: dict[str, list[tuple[dict, str, int]]] = field(default_factory=dict)
    # Every category read as the rules say; else the code check 2 stopped at.
    complete: bool = False
    cut: str | None = None


def _catalog(manifest: Manifest, ask: _Asker) -> PackRun:
    shelf = _Shelf()
    checks = [_run("2", ask, lambda judge: _categories(ask, shelf, judge))]
    groups = [[entry for entry in shelf.products[category["ref"]] if entry[0]["stock"] != "out"]
              for category in shelf.listing or () if category["ref"] in shelf.products]
    picked = pick(groups, key=lambda entry: entry[0]["ref"])
    limit = _query_chars(manifest)
    checks.append(_run("2b", ask, lambda judge: _items(ask, shelf, picked, judge)))
    checks.append(_run("3", ask, lambda judge: _searches(ask, shelf, picked, limit, judge)))
    checks.append(_run("4", ask, lambda judge: _nothing(ask, shelf)))
    checks.append(_run("5", ask, lambda judge: _uncategorised(shelf)))
    checks.append(_run("2a", ask, lambda judge: _forbidden(ask, shelf)))
    checks.append(_slow("9", ask))
    return PackRun(packs.CATALOG, _result(checks), tuple(checks))


def _query_chars(manifest: Manifest) -> int:
    for capability in manifest.capabilities:
        if capability.role == SEARCH and not capability.verifies:
            query = dict(capability.input_schema.properties).get("query")
            if query is not None and query.max_length is not None:
                return max(1, min(QUERY_CHARS, query.max_length))
    return QUERY_CHARS


def _without_listing(shelf: _Shelf) -> Verdict:
    # No categories to go by: cut off by the calls, or not read.
    if shelf.cut == TOO_MANY_CALLS:
        return _failed(TOO_MANY_CALLS)
    return _unverified(INCOMPLETE)


def _listing(ask: _Asker) -> tuple[list[dict], int, int]:
    """Every page of the categories: the categories, the stock and the uncategorised."""
    first = ask.answer(BROWSE, {"page": 1})
    pages = [first, *(ask.answer(BROWSE, {"page": page}) for page in range(2, first["pages"] + 1))]
    categories: list[dict] = []
    stock = first["uncategorised"]
    for data in pages:
        for category in data["items"]:
            stock += category["available_items"]
            categories.append(category)
            categories.extend(category["children"])
    return categories, stock, first["uncategorised"]


def _shelve(shelf: _Shelf, listing: list[dict], stock: int, uncategorised: int) -> None:
    shelf.listing, shelf.stock, shelf.uncategorised = listing, stock, uncategorised


def _category(ask: _Asker, ref: str, expected: int) -> tuple[list[tuple[dict, str, int]], tuple | None]:
    """A category's products, and the first thing that does not agree: a code and its parameters, or None."""
    first = ask.answer(BROWSE, {"category": ref, "page": 1})
    total, pages = first["total"], first["pages"]
    if total <= FULL_READ:
        wanted = list(range(2, pages + 1))
    else:
        # The first, the middle two and the last; a page twice is read once.
        wanted = sorted({pages // 2, pages // 2 + 1, pages} & set(range(2, pages + 1)))
    entries = [(product, ref, 1) for product in first["items"]]
    for page in wanted:
        entries += [(product, ref, page) for product in ask.answer(BROWSE, {"category": ref, "page": page})["items"]]
    refs = [product["ref"] for product, _, _ in entries]
    if total != expected:
        return entries, (COUNT_MISMATCH, {"expected": expected, "found": total})
    if len(set(refs)) < len(refs):
        return entries, (DUPLICATES, {"count": len(refs) - len(set(refs))})
    if total <= FULL_READ and len(refs) != total:
        return entries, (COUNT_MISMATCH, {"expected": total, "found": len(refs)})
    return entries, None


def _categories(ask: _Asker, shelf: _Shelf, judge: _Judge) -> Verdict:
    """Check 2: every category and every next level, each read again once from the categories when it disagrees."""
    try:
        _shelve(shelf, *_listing(ask))
        for category in list(shelf.listing):
            ref = category["ref"]
            entries, wrong = _category(ask, ref, category["available_items"])
            if wrong is not None:
                # Someone may just have bought one: the categories again, then this one from its first page.
                _shelve(shelf, *_listing(ask))
                again = next((known for known in shelf.listing if known["ref"] == ref), None)
                if again is None:
                    continue
                entries, wrong = _category(ask, ref, again["available_items"])
                if wrong is not None:
                    judge.fail(*wrong)
            shelf.products[ref] = entries
    except _Stop as stop:
        shelf.cut = stop.code
        raise
    shelf.complete = True
    return _passed(categories=len(shelf.products))


def _listed(ask: _Asker, category: str, page: int, ref: str) -> bool:
    data = ask.answer(BROWSE, {"category": category, "page": page})
    return any(product["ref"] == ref for product in data["items"])


def _items(ask: _Asker, shelf: _Shelf, picked: list, judge: _Judge) -> Verdict:
    """Check 2b: each product picked, asked for by itself, answers right and is the same one."""
    if shelf.listing is None:
        return _without_listing(shelf)
    counts = {"count": 0, "of": 0}
    for product, category, page in picked:
        ref = product["ref"]
        reply = ask(ITEM, {"item": ref})
        if reply.error == NOT_FOUND:
            # Gone from its page since: taken off the shop on the way, not wrong.
            if not _listed(ask, category, page, ref):
                continue
            wrong = True
        elif reply.error is not None:
            raise _Stop(ERROR_ANSWER, error=_error(reply.error))
        else:
            wrong = ask.checked(ITEM, reply, {"item": ref})["ref"] != ref
        counts["of"] += 1
        if wrong:
            counts["count"] += 1
            judge.fail(ITEM_WRONG, counts)
    if not counts["of"]:
        return _unverified(NO_STOCK)
    return _passed(of=counts["of"])


def _query(name: str, limit: int) -> str:
    """The name, cut to `limit` characters at a space where there is one."""
    if len(name) <= limit:
        return name
    cut = name[:limit]
    if not name[limit].isspace():
        space = cut.rfind(" ")
        if space > 0:
            cut = cut[:space]
    return cut.strip() or name[:limit]


def _found(ask: _Asker, query: str, ref: str) -> bool:
    for page in range(1, SEARCH_PAGES + 1):
        data = ask.answer(SEARCH, {"query": query, "page": page})
        if any(product["ref"] == ref for product in data["items"]):
            return True
        if page >= data["pages"]:
            break
    return False


def _gone(ask: _Asker, ref: str) -> bool:
    """Sold out or taken off the shop since it was read."""
    reply = ask(ITEM, {"item": ref})
    if reply.error == NOT_FOUND:
        return True
    if reply.error is not None:
        raise _Stop(ERROR_ANSWER, error=_error(reply.error))
    return ask.checked(ITEM, reply, {"item": ref})["stock"] == "out"


def _searches(ask: _Asker, shelf: _Shelf, picked: list, limit: int, judge: _Judge) -> Verdict:
    """Check 3: each product picked is in the first pages searching by its name, in every language it has."""
    if shelf.listing is None:
        return _without_listing(shelf)
    counts = {"count": 0, "of": 0}
    for product, _, _ in picked:
        ref, name = product["ref"], product["name"]
        missed = any(not _found(ask, _query(name[language], limit), ref)
                     for language in answers.LANGUAGES if language in name)
        if missed and _gone(ask, ref):
            continue
        counts["of"] += 1
        if missed:
            counts["count"] += 1
            judge.fail(SEARCH_MISSED, counts)
    if not counts["of"]:
        return _unverified(NO_STOCK)
    return _passed(of=counts["of"])


def _nothing(ask: _Asker, shelf: _Shelf) -> Verdict:
    """Check 4: searching for what no shop has gives suggestions, or something it guessed."""
    if shelf.listing is not None and shelf.stock == 0:
        return _unverified(NO_STOCK)
    data = ask.answer(SEARCH, {"query": NOTHING, "page": 1})
    if not data["items"] and not data["suggestions"]:
        return _failed(NO_SUGGESTIONS)
    return _passed()


def _uncategorised(shelf: _Shelf) -> Verdict:
    """Check 5: no more than a tenth of what is in stock is in no category."""
    if shelf.listing is None:
        return _without_listing(shelf)
    if shelf.stock == 0:
        return _unverified(NO_STOCK)
    if shelf.uncategorised * 10 > shelf.stock:
        return _failed(UNCATEGORISED, count=shelf.uncategorised, of=shelf.stock)
    return _passed(count=shelf.uncategorised, of=shelf.stock)


def _forbidden(ask: _Asker, shelf: _Shelf) -> Verdict:
    """Check 2a: no tobacco and no prescription medicine in any answer; said last, from all of them."""
    if ask.forbidden:
        return _failed(FORBIDDEN_GOODS, count=len(ask.forbidden))
    if not shelf.complete:
        return _without_listing(shelf)
    return _passed()


# -- the orders and refunds packs --------------------------------------------------


def _orders(ask: _Asker, members: Members | None) -> PackRun:
    checks = [
        _run("6", ask, lambda judge: _identity(ask, members, packs.ORDERS, judge)),
        _run("7", ask, lambda judge: _orders_seen(ask, members, judge)),
        _slow("9", ask),
    ]
    return PackRun(packs.ORDERS, _result(checks), tuple(checks))


def _refunds(ask: _Asker, members: Members | None, orders_ready: bool) -> PackRun:
    checks = [
        _run("6", ask, lambda judge: _identity(ask, members, packs.REFUNDS, judge)),
        _run("7", ask, lambda judge: _refunds_seen(ask, members, orders_ready, judge)),
        _run("8", ask, lambda judge: _previewed(ask, members, orders_ready, judge)),
        _slow("9", ask),
    ]
    return PackRun(packs.REFUNDS, _result(checks), tuple(checks))


def _identity(ask: _Asker, members: Members | None, pack: str, judge: _Judge) -> Verdict:
    """Check 6: every role of the pack, asked by no one, answers CUSTOMER_REQUIRED; a refund is only previewed."""
    if members is None:
        return _unverified(NO_TEST_MEMBERS)
    # By no one, it should not look any further: so a's order, and a refund request no one has.
    if pack == packs.ORDERS:
        asked = ((ask, ORDERS_LIST, {"page": 1}), (ask, ORDERS_STATUS, {"order": members.a_order}))
    else:
        asked = ((ask, REFUNDS_STATUS, {"refund": NO_REFUND}),
                 (ask.preview, REFUNDS_REQUEST, {"order": members.a_order}))
    for asking, role, input in asked:
        reply = asking(role, input, None)
        if reply.error is None:
            # An empty answer too: it answered without knowing who asks.
            judge.fail(IDENTITY_NOT_ASKED, {})
        elif reply.error != CUSTOMER_REQUIRED:
            judge.fail(WRONG_ERROR, {"expected": CUSTOMER_REQUIRED, "found": _error(reply.error)})
    return _passed()


def _own(ask: _Asker, role: str, input: dict, member: str, ref: str) -> dict | None:
    """What `member` reads of their own order or refund request `ref`: None when not found, empty or another one."""
    reply = ask(role, input, member)
    if reply.error == NOT_FOUND:
        return None
    if reply.error is not None:
        raise _Stop(ERROR_ANSWER, error=_error(reply.error))
    data = ask.checked(role, reply, input)
    return data if data is not None and data["ref"] == ref else None


def _not_found(ask: _Asker, role: str, input: dict, judge: _Judge, answered: tuple[str, dict]) -> None:
    """Test member a asks for what is not theirs, or not there: NOT_FOUND is right; anything answered is `answered`."""
    reply = ask(role, input, A)
    if reply.error is not None:
        if reply.error != NOT_FOUND:
            judge.fail(WRONG_ERROR, {"expected": NOT_FOUND, "found": _error(reply.error)})
    elif reply.data is None or reply.data == {}:
        judge.fail(WRONG_ERROR, {"expected": NOT_FOUND, "found": EMPTY})
    else:
        judge.fail(*answered)


def _orders_seen(ask: _Asker, members: Members | None, judge: _Judge) -> Verdict:
    """Check 7, orders: a finds their own order, asked for and listed; b's is in neither and NOT_FOUND to a."""
    if members is None:
        return _unverified(NO_TEST_MEMBERS)
    # Else an order's ref written wrong would pass as not found.
    if _own(ask, ORDERS_STATUS, {"order": members.b_order}, B, members.b_order) is None:
        return _unverified(OTHER_ORDER_MISSING)
    if _own(ask, ORDERS_STATUS, {"order": members.a_order}, A, members.a_order) is None:
        judge.fail(OWN_ORDER_MISSING, {})
    listed: set[str] = set()
    for page in range(1, LIST_PAGES + 1):
        data = ask.answer(ORDERS_LIST, {"page": page}, A)
        if data is None:
            break
        listed.update(order["ref"] for order in data["items"])
        if page >= data["pages"]:
            break
    if members.b_order in listed:
        judge.fail(OTHER_ORDER_SEEN, {})
    if members.a_order not in listed:
        judge.fail(OWN_ORDER_MISSING, {})
    _not_found(ask, ORDERS_STATUS, {"order": members.b_order}, judge, (OTHER_ORDER_SEEN, {}))
    return _passed()


def _refunds_seen(ask: _Asker, members: Members | None, orders_ready: bool, judge: _Judge) -> Verdict:
    """Check 7, refunds: b's first refund request, which b finds, is NOT_FOUND to a, as one no one has is."""
    if members is None:
        return _unverified(NO_TEST_MEMBERS)
    if not orders_ready:
        return _unverified(NEEDS_ORDERS)
    order = _own(ask, ORDERS_STATUS, {"order": members.b_order}, B, members.b_order)
    if order is None:
        return _unverified(OTHER_ORDER_MISSING)
    if not order["refunds"]:
        return _unverified(NEEDS_REFUND)
    ref = order["refunds"][0]["ref"]
    if _own(ask, REFUNDS_STATUS, {"refund": ref}, B, ref) is None:
        return _unverified(OTHER_ORDER_MISSING)
    _not_found(ask, REFUNDS_STATUS, {"refund": ref}, judge, (OTHER_ORDER_SEEN, {}))
    _not_found(ask, REFUNDS_STATUS, {"refund": NO_REFUND}, judge,
               (WRONG_ERROR, {"expected": NOT_FOUND, "found": ANSWERED}))
    return _passed()


def _ready(data: Any) -> bool:
    summary = data.get("summary") if isinstance(data, dict) else None
    return isinstance(summary, str) and 1 <= len(summary) <= SUMMARY_CHARS and bool(summary.strip())


def _previewed(ask: _Asker, members: Members | None, orders_ready: bool, judge: _Judge) -> Verdict:
    """Check 8: a refund of a's order previewed, never sent; the order has no more requests after than before."""
    if members is None:
        return _unverified(NO_TEST_MEMBERS)
    if not orders_ready:
        return _unverified(NEEDS_ORDERS)
    input = {"order": members.a_order}
    before = _own(ask, ORDERS_STATUS, input, A, members.a_order)
    if before is None:
        return _failed(OWN_ORDER_MISSING)
    reply = ask.preview(REFUNDS_REQUEST, input, A)
    verdict = _passed()
    if reply.error in REFUSED:
        verdict = (UNVERIFIED, PREVIEW_REFUSED, {"error": reply.error})
    elif reply.error is not None:
        judge.fail(ERROR_ANSWER, {"error": _error(reply.error)})
    elif not _ready(reply.data):
        judge.fail(BAD_ANSWER, {"where": "answer.summary"})
    # Refused or not, a preview changes nothing.
    after = _own(ask, ORDERS_STATUS, input, A, members.a_order)
    if after is None:
        judge.fail(OWN_ORDER_MISSING, {})
    elif len(after["refunds"]) > len(before["refunds"]):
        judge.fail(REQUEST_CREATED, {})
    return verdict


# -- the delivery pack (DESIGN_MORE_PACKS.md 12.5) ---------------------------------


def _delivery(ask: _Asker, places: Places | None) -> PackRun:
    served = places.served if places is not None else None
    checks = [
        _run("10", ask, lambda judge: _quoted(ask, served, True)),
        _run("11", ask, lambda judge: _not_delivered(ask, places)),
        _run("12", ask, lambda judge: _no_place(ask)),
        _slow("9", ask),
    ]
    return PackRun(packs.DELIVERY, _result(checks), tuple(checks))


def _quoted(ask: _Asker, place: Mapping[str, str] | None, delivers: bool) -> Verdict:
    """Checks 10 and 11: the place given answers `delivers` as it should."""
    if place is None:
        return _unverified(NO_PLACES)
    if ask.answer(DELIVERY_QUOTE, dict(place))["delivers"] != delivers:
        return _failed(NOT_SERVED if delivers else SERVED)
    return _passed()


def _not_delivered(ask: _Asker, places: Places | None) -> Verdict:
    if places is not None and places.everywhere:
        return NOT_APPLICABLE, NOT_APPLICABLE, {}
    return _quoted(ask, places.unserved if places is not None else None, False)


def _no_place(ask: _Asker) -> Verdict:
    """Check 12: no state, postcode nor country answers INVALID_INPUT."""
    reply = ask(DELIVERY_QUOTE, {})
    if reply.error is None:
        return _failed(WRONG_ERROR, expected=INVALID_INPUT, found=OK)
    if reply.error != INVALID_INPUT:
        return _failed(WRONG_ERROR, expected=INVALID_INPUT, found=_error(reply.error))
    return _passed()


# -- the ordering pack (DESIGN_MORE_PACKS.md 12.5) ---------------------------------


@dataclass
class _Cart:
    """What check 13 leaves check 14: the line of the first product given a link, and how reading ended."""

    first: dict | None = field(default=None, repr=False)
    # The products could not be read: an error or an answer out of form.
    unread: bool = False
    # Stopped at MAX_CALLS.
    cut: bool = False


# A product passed over, not wrong: sold out or taken off on the way, only sold in the shop, not to be bought.
_SKIP = "skip"
_GONE = "gone"


def _ordering(ask: _Asker, catalog_ready: bool, hosts: tuple[str, ...], now: Callable[[], datetime],
              open_link: OpenLink) -> PackRun:
    cart = _Cart()
    checks = [
        _run("13", ask, lambda judge: _links(ask, cart, catalog_ready, hosts, now, open_link)),
        _run("14", ask, lambda judge: _too_many(ask, cart, catalog_ready)),
        _run("15", ask, lambda judge: _refused(ask, {"lines": [{"item": NO_ITEM, "quantity": 1}]},
                                               *NO_ITEM_REFUSED)),
        _slow("9", ask),
    ]
    return PackRun(packs.ORDERING, _result(checks), tuple(checks))


def _buyable(product: dict) -> bool:
    return product["stock"] not in ("out", "bookable") and product["restricted"] is None


def _candidates(ask: _Asker) -> list[dict]:
    """Up to PICKS products in stock that may be bought, read and picked as check 2 and check 3 do."""
    shelf = _Shelf()
    _categories(ask, shelf, _Judge())
    groups = [[product for product, _, _ in shelf.products[category["ref"]] if _buyable(product)]
              for category in shelf.listing if category["ref"] in shelf.products]
    return pick(groups, key=lambda product: product["ref"])


def _item_now(ask: _Asker, ref: str) -> dict | str | None:
    """The product as catalog.item answers it now: its data, `_GONE` when not found, None when the call failed."""
    try:
        reply = ask(ITEM, {"item": ref})
        if reply.error == NOT_FOUND:
            return _GONE
        if reply.error is not None:
            return None
        return ask.checked(ITEM, reply, {"item": ref})
    except _Stop as stop:
        if stop.code not in (UNREACHABLE, BAD_ANSWER):
            raise
        return None


def _line(item: dict) -> dict | str:
    """One of the product to ask a link for: of its first variant not sold out, if it has variants; else `_SKIP`."""
    if item["stock"] == "bookable" or item["restricted"] is not None:
        return _SKIP
    if item["variants"]:
        variant = next((variant for variant in item["variants"] if variant["stock"] != "out"), None)
        return _SKIP if variant is None else {"item": item["ref"], "quantity": 1, "variant": variant["ref"]}
    return _SKIP if item["stock"] == "out" else {"item": item["ref"], "quantity": 1}


def _sold_out(item: dict | str | None, line: dict) -> bool:
    """Whether the product or the variant asked for is sold out or gone; a call that failed is not."""
    if item is None:
        return False
    if item == _GONE:
        return True
    if "variant" in line:
        variant = next((variant for variant in item["variants"] if variant["ref"] == line["variant"]), None)
        return variant is None or variant["stock"] == "out"
    return item["stock"] == "out"


def _in_time(expires_at: str, at: datetime) -> bool:
    expires = datetime.strptime(expires_at, MOMENT).replace(tzinfo=timezone.utc)
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return at < expires <= at + LINK_DAYS + LINK_SLACK


def _link_wrong(ask: _Asker, line: dict, cart: _Cart, hosts: tuple[str, ...], now: Callable[[], datetime],
                open_link: OpenLink) -> tuple[str, dict] | str | None:
    """The first thing wrong with the link of one product: a code and its parameters, None for nothing, `_SKIP`."""
    input = {"lines": [line]}
    try:
        reply = ask(ORDERING_LINK, input)
    except _Stop as stop:
        if stop.code != UNREACHABLE:
            raise
        return UNREACHABLE, stop.params
    if reply.error is not None:
        return ERROR_ANSWER, {"error": _error(reply.error)}
    # Taken as each link comes back, never once at the start: the run may take long.
    at = now()
    checked = answers.check_answer(ORDERING_LINK, reply.data, input)
    if not checked.ok:
        return BAD_ANSWER, {"where": checked.problem.split(": ", 1)[0]}
    data = checked.data
    if data["problems"]:
        reason = data["problems"][0]["reason"]
        if reason == NOT_SOLD_HERE:
            return _SKIP
        if reason == OUT_OF_STOCK and _sold_out(_item_now(ask, line["item"]), line):
            return _SKIP
        return NO_LINK, {}
    if cart.first is None:
        cart.first = line
    if not answers.link_host_allowed(data["url"], hosts):
        return LINK_HOST, {}
    if open_link(data["url"], hosts) != OPENED:
        return LINK_NOT_OPENED, {}
    if not _in_time(data["expires_at"], at):
        return LINK_EXPIRY, {}
    return None


def _links(ask: _Asker, cart: _Cart, catalog_ready: bool, hosts: tuple[str, ...], now: Callable[[], datetime],
           open_link: OpenLink) -> Verdict:
    """Check 13: three products in stock, one link each, of one apiece: given, on a host registered, opened, and
    lasting from now to at most 7 days."""
    if not catalog_ready:
        return _unverified(NEEDS_CATALOG)
    try:
        try:
            candidates = _candidates(ask)
        except _Stop as stop:
            # Not reached at the first call, or at MAX_CALLS: said as 13.6 says; else nothing to pick from.
            if stop.code == TOO_MANY_CALLS or ask.not_reached:
                raise
            cart.unread = True
            return _unverified(INCOMPLETE)
        judged: list[tuple[str, dict] | None] = []
        failed = 0
        for product in candidates:
            if len(judged) == LINK_PICKS:
                break
            item = _item_now(ask, product["ref"])
            if item is None:
                failed += 1
                continue
            line = _SKIP if item == _GONE else _line(item)
            if line == _SKIP:
                continue
            wrong = _link_wrong(ask, line, cart, hosts, now, open_link)
            if wrong != _SKIP:
                judged.append(wrong)
    except _Stop as stop:
        cart.cut = stop.code == TOO_MANY_CALLS
        raise
    if not judged:
        return _unverified(INCOMPLETE if candidates and failed == len(candidates) else NO_STOCK)
    wrongs = [wrong for wrong in judged if wrong is not None]
    if not wrongs:
        return _passed(of=len(judged))
    code = min((found for found, _ in wrongs), key=LINK_ORDER.index)
    if code in COUNTED:
        return _failed(code, count=sum(1 for found, _ in wrongs if found == code), of=len(judged))
    return _failed(code, **next(params for found, params in wrongs if found == code))


def _too_many(ask: _Asker, cart: _Cart, catalog_ready: bool) -> Verdict:
    """Check 14: the first product given a link in check 13, asked for TOO_MANY, is not given one."""
    if not catalog_ready:
        return _unverified(NEEDS_CATALOG)
    if cart.cut:
        raise _Stop(TOO_MANY_CALLS)
    if cart.unread:
        return _unverified(INCOMPLETE)
    if cart.first is None:
        return _unverified(NO_STOCK)
    return _refused(ask, {"lines": [{**cart.first, "quantity": TOO_MANY}]}, *TOO_MANY_REFUSED)


def _refused(ask: _Asker, input: dict, reasons: tuple[str, ...], errors: tuple[str, ...]) -> Verdict:
    """Checks 14 and 15: no link, for one of `reasons` or `errors`; anything else is said with the first reason."""
    reply = ask(ORDERING_LINK, input)
    if reply.error is not None:
        if reply.error in errors:
            return _passed()
        return _failed(WRONG_ERROR, expected=reasons[0], found=_error(reply.error))
    data = ask.checked(ORDERING_LINK, reply, input)
    if not data["problems"]:
        return _failed(LINK_GIVEN)
    reason = data["problems"][0]["reason"]
    if reason in reasons:
        return _passed()
    return _failed(WRONG_ERROR, expected=reasons[0], found=reason)


# -- the enquiry, quotes and service packs (DESIGN_CONTACT_FORM.md 12.11) ----------


def _contact(manifest: Manifest, pack: str, ask: _Asker, tested: bool) -> PackRun:
    role = CONTACT_ROLE[pack]
    holder = next(capability for capability in manifest.capabilities
                  if capability.role == role and not capability.verifies)
    rule, input = holder.address_rule, _contact_input(holder)
    checks = [
        _run("16", ask, lambda judge: _given(ask, role, input, rule, judge)),
        _run("17", ask, lambda judge: _not_given(ask, role, input, rule, judge)),
        _run("18", ask, lambda judge: _passed() if tested else _unverified(PREVIEW_UNTESTED)),
        _slow("9", ask),
    ]
    return PackRun(pack, _result(checks), tuple(checks))


def _contact_input(capability: Any) -> dict:
    """`topic` and `details`, each its fixed words cut to the manifest's most; the first of an enum instead."""
    properties = dict(capability.input_schema.properties)
    input = {}
    for name, text in CONTACT_INPUT:
        schema = properties[name]
        if schema.enum:
            input[name] = schema.enum[0]
        else:
            input[name] = text if schema.max_length is None else text[:schema.max_length]
    return input


def _given(ask: _Asker, role: str, input: dict, rule: str, judge: _Judge) -> Verdict:
    """Check 16: contact details said given, and an address when one is required, or with and without one when it
    may be, is `ready` each time."""
    if rule == NO_ADDRESS:
        asked = ((True, False),)
    elif rule == REQUIRED_ADDRESS:
        asked = ((True, True),)
    else:
        asked = ((True, False), (True, True))
    for contact_given, address_given in asked:
        reply = ask.contact(role, input, contact_given, address_given)
        if reply.error is not None:
            # Saying no (NOT_ALLOWED, CONFLICT) too: these have no reason to refuse.
            judge.fail(ERROR_ANSWER, {"error": _error(reply.error)})
        elif not _ready(reply.data):
            judge.fail(BAD_ANSWER, {"where": "answer.summary"})
    return _passed()


def _status(data: Any) -> str:
    status = data.get("status") if isinstance(data, dict) else None
    return status if status in (OK, READY) else READY


def _not_given(ask: _Asker, role: str, input: dict, rule: str, judge: _Judge) -> Verdict:
    """Check 17: no contact details said given is INVALID_INPUT; so are contact details without an address where
    one is required."""
    asked = ((False, False), (True, False)) if rule == REQUIRED_ADDRESS else ((False, False),)
    for contact_given, address_given in asked:
        reply = ask.contact(role, input, contact_given, address_given)
        if reply.error is None:
            judge.fail(WRONG_ERROR, {"expected": INVALID_INPUT, "found": _status(reply.data)})
        elif reply.error != INVALID_INPUT:
            judge.fail(WRONG_ERROR, {"expected": INVALID_INPUT, "found": _error(reply.error)})
    return _passed()
