"""Accepting a business system's packs: the checks the program runs (CHAT-TASK-204, CHAT-TASK-205).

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
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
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
CODES = (BAD_ANSWER, ERROR_ANSWER, UNREACHABLE, NOT_REACHED, TOO_MANY_CALLS, DUPLICATES, COUNT_MISMATCH,
         FORBIDDEN_GOODS, INCOMPLETE, ITEM_WRONG, SEARCH_MISSED, NO_SUGGESTIONS, UNCATEGORISED, NO_STOCK,
         NO_TEST_MEMBERS, IDENTITY_NOT_ASKED, OWN_ORDER_MISSING, OTHER_ORDER_MISSING, OTHER_ORDER_SEEN,
         WRONG_ERROR, NEEDS_ORDERS, NEEDS_REFUND, PREVIEW_REFUSED, REQUEST_CREATED, SLOW_CODE)

# What `wrong_error` found when it was no error: an empty answer, or one with something in it.
EMPTY = "empty"
ANSWERED = "answer"

# Each pack's checks, in the order they run.
CATALOG_CHECKS = ("2", "2b", "3", "4", "5", "2a", "9")
ORDERS_CHECKS = ("6", "7", "9")
REFUNDS_CHECKS = ("6", "7", "8", "9")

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


def accept(manifest: Manifest, to_check: Iterable[str], read: Ask, preview: Ask,
           members: Members | None = None) -> tuple[PackRun, ...]:
    """Each pack asked for, in app.integrations.packs' order, with its checks; never sends a write.

    Test members a and b that are one member, or have one order, are refused
    before anything is asked.
    """
    to_check = set(to_check)
    for pack in to_check:
        if pack not in packs.PACKS:
            raise ValueError("not a pack")
    given = members if members is not None and members.given else None
    if given is not None and (given.a_customer == given.b_customer or given.a_order == given.b_order):
        raise ValueError("test members a and b must be two members, each with an order of their own")
    # The refunds pack's checks 7 and 8 read orders by orders.status.
    orders_ready = any(judged.pack == packs.ORDERS and judged.ready for judged in packs.judge(manifest))
    run = {
        packs.CATALOG: lambda ask: _catalog(manifest, ask),
        packs.ORDERS: lambda ask: _orders(ask, given),
        packs.REFUNDS: lambda ask: _refunds(ask, given, orders_ready),
    }
    calls = _Calls()
    return tuple(run[pack](_Asker(read, preview, calls)) for pack in packs.PACKS if pack in to_check)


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

    def __init__(self, read: Ask, preview: Ask, calls: _Calls) -> None:
        self.read = read
        self.previewing = preview
        self.calls = calls
        self.made = 0
        self.slowest = 0.0
        self.not_reached = False
        self.forbidden: set[tuple[str, str]] = set()

    def __call__(self, role: str, input: dict, member: str | None = None) -> Reply:
        return self._ask(self.read, role, input, member)

    def preview(self, role: str, input: dict, member: str | None = None) -> Reply:
        return self._ask(self.previewing, role, input, member)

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
