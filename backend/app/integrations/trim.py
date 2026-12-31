"""The share of a capability pack's answer the console and the history keep (CHAT-TASK-202, CHAT-TASK-208).

DESIGN_CAPABILITY_PACKS.md 4.1, DESIGN_MORE_PACKS.md 12.2 and SUPPORT_CONTRACT_V1.md 12.4. Pure: no
database, no network, no clock; nothing calls this yet.

`trim_answer` takes a role and an answer that `answers.check_answer` passed and
gives the copy the console and the history keep, at most `MAX_KEPT_CHARS`
characters of `as_text`. The model is given the whole answer in its own turn;
that one is never changed here, the copy is built on its own.

Nothing is cut in the middle. A page loses whole entries from the end and says
in `items_not_kept` how many; `total`, `page` and `pages` stay, so page 2 still
starts at entry 11. One product loses its `description` first
(`description_not_kept`), then variants from the end (`variants_not_kept`); one
order loses lines from the end (`lines_not_kept`). A delivery quote loses
options from the end (`options_not_kept`); a cart link, given here already
without its url (`answers.without_link`), loses problems from the end
(`problems_not_kept`). At least one entry of each
list is kept while that is enough; only an answer whose smallest whole form is
still too long gives up the last one, and the count says so, so a kept answer
never reads as "none". An answer that fits is kept as it came.
"""
from __future__ import annotations

import copy
import json

from app.integrations.answers import (
    CATALOG_BROWSE,
    CATALOG_ITEM,
    CATALOG_SEARCH,
    DELIVERY_QUOTE,
    ORDERING_LINK,
    ORDERS_LIST,
    ORDERS_STATUS,
)

MAX_KEPT_CHARS = 2000


def as_text(data: object) -> str:
    """The answer as the console and the history store it; its length is what `MAX_KEPT_CHARS` counts."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def trim_answer(role: str, data: dict | None, limit: int = MAX_KEPT_CHARS) -> dict | None:
    """A copy of the answer short enough to keep; `data` itself is left as it was. `None` ("none") stays `None`."""
    if not isinstance(data, dict):
        return data
    kept = copy.deepcopy(data)
    if len(as_text(kept)) <= limit:
        return kept
    if role in (CATALOG_BROWSE, CATALOG_SEARCH) and kept.get("kind") == "categories":
        _categories(kept, limit)
    elif role in (CATALOG_BROWSE, CATALOG_SEARCH) and kept.get("kind") == "products":
        _products(kept, limit)
    elif role == ORDERS_LIST:
        _drop(kept, kept, "items", "items_not_kept", 1, limit)
        _drop(kept, kept, "items", "items_not_kept", 0, limit)
    elif role == CATALOG_ITEM:
        _item(kept, limit)
    elif role == ORDERS_STATUS:
        _order(kept, limit)
    elif role == DELIVERY_QUOTE:
        _drop(kept, kept, "options", "options_not_kept", 1, limit)
        _drop(kept, kept, "options", "options_not_kept", 0, limit)
    elif role == ORDERING_LINK:
        _drop(kept, kept, "problems", "problems_not_kept", 1, limit)
        _drop(kept, kept, "problems", "problems_not_kept", 0, limit)
    # Any other role (a refund) is small enough by its own rules and kept whole.
    return kept


def _drop(root: dict, holder: dict, key: str, note: str, keep: int, limit: int) -> None:
    """Whole entries off the end of `holder[key]` until `root` fits or `keep` are left; `holder[note]` counts them."""
    entries = holder.get(key)
    if not isinstance(entries, list):
        return
    while len(as_text(root)) > limit and len(entries) > keep:
        entries.pop()
        holder[note] = holder.get(note, 0) + 1


def _categories(kept: dict, limit: int) -> None:
    _drop(kept, kept, "items", "items_not_kept", 1, limit)
    # One category whose next level is too long loses children from the end, not its own name.
    for category in kept.get("items", []):
        _drop(kept, category, "children", "children_not_kept", 0, limit)
    _drop(kept, kept, "items", "items_not_kept", 0, limit)


def _products(kept: dict, limit: int) -> None:
    _drop(kept, kept, "items", "items_not_kept", 1, limit)
    # With no products on the page the suggestions are the answer, so one stays as long as it can.
    _drop(kept, kept, "suggestions", "suggestions_not_kept", 1 if not kept.get("items") else 0, limit)
    _drop(kept, kept, "items", "items_not_kept", 0, limit)
    _drop(kept, kept, "suggestions", "suggestions_not_kept", 0, limit)


def _item(kept: dict, limit: int) -> None:
    if "description" in kept:
        del kept["description"]
        kept["description_not_kept"] = True
    _drop(kept, kept, "variants", "variants_not_kept", 1, limit)
    _drop(kept, kept, "variants", "variants_not_kept", 0, limit)


def _order(kept: dict, limit: int) -> None:
    _drop(kept, kept, "lines", "lines_not_kept", 1, limit)
    _drop(kept, kept, "refunds", "refunds_not_kept", 1, limit)
    _drop(kept, kept, "lines", "lines_not_kept", 0, limit)
    _drop(kept, kept, "refunds", "refunds_not_kept", 0, limit)
