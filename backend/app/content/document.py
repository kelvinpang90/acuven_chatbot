"""The content document and its rules, touching no database (CHAT-TASK-223).

DESIGN_SELF_SERVICE_CONTENT.md sections 15.2 and 15.3. Nothing is read here: no
database, no settings, no clock, and nothing is logged. New item ids come from
a function the caller may give, so a test can fix them.

A refusal names only codes, the section, the item's number and the field: never
a word of the content, so pages and logs can show it as it is.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

COMPANY = "company"
HOURS = "hours"
PRODUCTS = "products"
FAQ = "faq"
POLICIES = "policies"
VOICE = "voice"
SECTIONS = (COMPANY, HOURS, PRODUCTS, FAQ, POLICIES, VOICE)
ITEM_SECTIONS = (PRODUCTS, FAQ, POLICIES)

# Why a section is refused (15.2).
UNKNOWN_FIELD = "unknown_field"
MISSING_FIELD = "missing_field"
WRONG_TYPE = "wrong_type"
REQUIRED = "required"
TOO_LONG = "too_long"
TOO_MANY = "too_many"
BAD_VALUE = "bad_value"
BAD_TEXT = "bad_text"
UNKNOWN_ID = "unknown_id"
DUPLICATE_ID = "duplicate_id"
RESTRICTED_ITEM = "restricted_item"
MAX_PROBLEMS = 50

# A product's restriction, as contract 12.5's `restricted`, plus "not chosen yet".
UNRESTRICTED = None
HEALTH = "health"
ALCOHOL = "alcohol"
OTC_MEDICINE = "otc_medicine"
UNSET = "unset"
RESTRICTED_VALUES = (UNRESTRICTED, HEALTH, ALCOHOL, OTC_MEDICINE, UNSET)
# Never stored: a section carrying one is refused whole.
REFUSED_RESTRICTED = ("tobacco", "prescription")

TONES = ("warm", "professional", "short")
DEFAULT_TONE = "warm"

# What the AI is told never to mention (15.4). The first three always; the
# other two while that kind is not opened.
NEVER_MENTION_ALWAYS = ("tobacco", "e-cigarettes and vapes", "prescription medicine")
NEVER_MENTION_UNLESS_OPENED = {ALCOHOL: "alcohol", OTC_MEDICINE: "over-the-counter medicine"}

# Bytes of the unfiltered context_data; 1 KB is 1,024 (15.2).
PUBLISH_LIMIT_BYTES = 120 * 1024
DRAFT_LIMIT_BYTES = 200 * 1024

# Each item section's text fields: (name, longest, required, keeps newlines).
_ITEM_FIELDS = {
    PRODUCTS: (
        ("name", 200, True, False),
        ("category", 100, False, False),
        ("price", 200, False, False),
        ("description", 1000, False, True),
    ),
    FAQ: (("question", 500, True, False), ("answer", 2000, True, True)),
    POLICIES: (("title", 100, True, False), ("text", 3000, True, True)),
}
_MAX_ITEMS = {PRODUCTS: 500, FAQ: 200, POLICIES: 20}
# What two items are compared on: everything but the id and the source.
_ITEM_CONTENT = {
    PRODUCTS: ("name", "category", "price", "description", "restricted"),
    FAQ: ("question", "answer"),
    POLICIES: ("title", "text"),
}
# The sections without items, field by field; a list counts as one field.
_BLOCK_FIELDS = {
    COMPANY: ("name", "about", "addresses", "phone", "email", "website"),
    HOURS: ("regular", "holidays"),
    VOICE: ("name", "tone", "handover_topics"),
}

_COMPANY_TEXT = (
    ("name", 100, False),
    ("about", 1000, True),
    ("phone", 50, False),
    ("email", 254, False),
    ("website", 500, False),
)
_ADDRESS_LENGTH = 300
_MAX_ADDRESSES = 10
_HOURS_LENGTH = 1000  # the two fields together
_ASSISTANT_NAME_LENGTH = 50
_TOPIC_LENGTH = 100
_MAX_TOPICS = 20

ID_PATTERN = re.compile(r"[0-9a-f]{12}")
_ID_TRIES = 100

_NEWLINES = re.compile("\r\n|\r| | ")
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_SPACES = re.compile(r"\s+")
_LINE_END_SPACES = re.compile(r"[^\S\n]+$", re.MULTILINE)
_BLANK_LINES = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class Problem:
    """One thing wrong in a section: no word of the content is in it."""

    code: str
    section: str
    index: int | None = None  # the item's number from 1; None for company and hours
    field: str | None = None

    def as_dict(self) -> dict:
        return {"code": self.code, "section": self.section, "index": self.index, "field": self.field}


class InvalidContent(ValueError):
    """A section is refused whole; `problems` lists why, at most MAX_PROBLEMS."""

    def __init__(self, problems: Iterable[Problem]):
        self.problems = tuple(problems)
        super().__init__(f"the section has {len(self.problems)} problem(s)")


def empty_document() -> dict:
    """The document a new draft starts from."""
    return {
        COMPANY: {"name": "", "about": "", "addresses": [], "phone": "", "email": "", "website": "", "sources": {}},
        HOURS: {"regular": "", "holidays": "", "sources": {}},
        PRODUCTS: [],
        FAQ: [],
        POLICIES: [],
        VOICE: {"name": "", "tone": DEFAULT_TONE, "handover_topics": []},
    }


def new_id() -> str:
    """12 random lowercase hex digits."""
    return secrets.token_hex(6)


def clean_text(value: str, *, multiline: bool) -> str | None:
    """`value` tidied as 15.2 says, or None when it has a lone surrogate."""
    if _LONE_SURROGATE.search(value):
        return None
    text = _NEWLINES.sub("\n", value).replace("\t", " ")
    text = "".join(ch for ch in text if ch == "\n" or unicodedata.category(ch) != "Cc")
    if multiline:
        text = _LINE_END_SPACES.sub("", text)
        text = _BLANK_LINES.sub("\n\n", text)
    else:
        text = _SPACES.sub(" ", text)
    return text.strip()


class _Check:
    """Collects one section's problems while its fields are read."""

    def __init__(self, section: str):
        self.section = section
        self.problems: list[Problem] = []

    def add(self, code: str, index: int | None = None, field: str | None = None) -> None:
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append(Problem(code, self.section, index, field))

    def unknown(self, entry: dict, known: Iterable[str], index: int | None = None) -> None:
        known = set(known)
        for key in entry:
            if key not in known:
                self.add(UNKNOWN_FIELD, index)

    def text(self, entry: dict, key: str, longest: int | None, *, index: int | None = None,
             required: bool = False, multiline: bool = False) -> str:
        if key not in entry:
            if required:
                self.add(REQUIRED, index, key)
            return ""
        raw = entry[key]
        if not isinstance(raw, str):
            self.add(WRONG_TYPE, index, key)
            return ""
        value = clean_text(raw, multiline=multiline)
        if value is None:
            self.add(BAD_TEXT, index, key)
            return ""
        if required and not value:
            self.add(REQUIRED, index, key)
        elif longest is not None and len(value) > longest:
            self.add(TOO_LONG, index, key)
        return value

    def text_list(self, entry: dict, key: str, longest: int, most: int) -> list[str]:
        """Empty ones dropped and repeats kept once, then counted."""
        if key not in entry:
            return []
        raw = entry[key]
        if not isinstance(raw, list):
            self.add(WRONG_TYPE, None, key)
            return []
        values: list[str] = []
        kept: set[str] = set()
        for element in raw:
            if not isinstance(element, str):
                self.add(WRONG_TYPE, None, key)
                continue
            value = clean_text(element, multiline=False)
            if value is None:
                self.add(BAD_TEXT, None, key)
                continue
            if not value or value in kept:
                continue
            if len(value) > longest:
                self.add(TOO_LONG, None, key)
            kept.add(value)
            values.append(value)
        if len(values) > most:
            self.add(TOO_MANY, None, key)
        return values


def _read_company(check: _Check, raw: dict) -> dict:
    check.unknown(raw, _BLOCK_FIELDS[COMPANY])
    fields = {key: check.text(raw, key, longest, multiline=multiline) for key, longest, multiline in _COMPANY_TEXT}
    addresses = check.text_list(raw, "addresses", _ADDRESS_LENGTH, _MAX_ADDRESSES)
    return {key: addresses if key == "addresses" else fields[key] for key in _BLOCK_FIELDS[COMPANY]}


def _read_hours(check: _Check, raw: dict) -> dict:
    check.unknown(raw, _BLOCK_FIELDS[HOURS])
    # Only the two together have a limit, and going over it is told on `regular`.
    regular = check.text(raw, "regular", None, multiline=True)
    holidays = check.text(raw, "holidays", None, multiline=True)
    if len(regular) + len(holidays) > _HOURS_LENGTH:
        check.add(TOO_LONG, None, "regular")
    return {"regular": regular, "holidays": holidays}


def _read_voice(check: _Check, raw: dict) -> dict:
    check.unknown(raw, _BLOCK_FIELDS[VOICE])
    name = check.text(raw, "name", _ASSISTANT_NAME_LENGTH)
    tone = raw.get("tone", DEFAULT_TONE)
    if not isinstance(tone, str):
        check.add(WRONG_TYPE, None, "tone")
    elif tone not in TONES:
        check.add(BAD_VALUE, None, "tone")
    topics = check.text_list(raw, "handover_topics", _TOPIC_LENGTH, _MAX_TOPICS)
    return {"name": name, "tone": tone, "handover_topics": topics}


def _read_restricted(check: _Check, entry: dict, index: int) -> object:
    if "restricted" not in entry:
        check.add(MISSING_FIELD, index, "restricted")
        return UNSET
    value = entry["restricted"]
    if value is not None and not isinstance(value, str):
        check.add(WRONG_TYPE, index, "restricted")
    elif value in REFUSED_RESTRICTED:
        check.add(RESTRICTED_ITEM, index, "restricted")
    elif value not in RESTRICTED_VALUES:
        check.add(BAD_VALUE, index, "restricted")
    return value


def _read_items(check: _Check, section: str, raw: object, existing: set[str]) -> list[dict]:
    """Each item as given, tidied; "id" is the one it brought, or None."""
    if not isinstance(raw, list):
        check.add(WRONG_TYPE)
        return []
    if len(raw) > _MAX_ITEMS[section]:
        check.add(TOO_MANY)
    known = ["id", *_ITEM_CONTENT[section]]
    brought: set[str] = set()
    items = []
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            check.add(WRONG_TYPE, index)
            continue
        check.unknown(entry, known, index)
        item: dict = {"id": None}
        raw_id = entry.get("id", "")
        if not isinstance(raw_id, str):
            check.add(WRONG_TYPE, index, "id")
        elif raw_id:
            if raw_id not in existing:
                check.add(UNKNOWN_ID, index, "id")
            elif raw_id in brought:
                check.add(DUPLICATE_ID, index, "id")
            else:
                brought.add(raw_id)
                item["id"] = raw_id
        for key, longest, required, multiline in _ITEM_FIELDS[section]:
            item[key] = check.text(entry, key, longest, index=index, required=required, multiline=multiline)
        if section == PRODUCTS:
            item["restricted"] = _read_restricted(check, entry, index)
        items.append(item)
    return items


def typed_source(username: str) -> dict:
    return {"kind": "typed", "by": username}


def _edited_source(before: dict | None, username: str) -> dict:
    """A changed field's source: a file's stays, marked as edited (C-14)."""
    if before is not None and before.get("kind") == "file":
        return {**before, "edited_by": username}
    return typed_source(username)


def _block_sources(fields: dict, before: dict, username: str) -> dict:
    """One source per field; an unchanged one keeps its own, an emptied one has none."""
    old = before.get("sources") or {}
    sources = {}
    for key, value in fields.items():
        if not value:
            continue
        if value == before.get(key):
            if key in old:
                sources[key] = copy.deepcopy(old[key])
        else:
            sources[key] = _edited_source(old.get(key), username)
    return sources


def _fresh_id(make_id: Callable[[], str], taken: set[str]) -> str:
    for _ in range(_ID_TRIES):
        candidate = make_id()
        if not isinstance(candidate, str) or ID_PATTERN.fullmatch(candidate) is None:
            raise ValueError("make_id gave no 12-digit lowercase hex id")
        if candidate not in taken:
            taken.add(candidate)
            return candidate
    raise RuntimeError("make_id gave no unused id")


def all_ids(document: Mapping) -> set[str]:
    return {item["id"] for section in ITEM_SECTIONS for item in document[section]}


def replace_section(document: Mapping, section: str, raw: object, *, username: str,
                    make_id: Callable[[], str] = new_id) -> dict:
    """A copy of `document` with `section` replaced whole by what the page sent.

    Raises InvalidContent, changing nothing, when anything in it is wrong. Ids and
    sources are written here only: an item bringing an id of this section keeps
    it, one without gets a new one (15.2, C-14).
    """
    if section not in SECTIONS:
        raise ValueError("no such section")
    check = _Check(section)
    if section in ITEM_SECTIONS:
        before_items = {item["id"]: item for item in document[section]}
        items = _read_items(check, section, raw, set(before_items))
    elif not isinstance(raw, dict):
        check.add(WRONG_TYPE)
    elif section == COMPANY:
        fields = _read_company(check, raw)
    elif section == HOURS:
        fields = _read_hours(check, raw)
    else:
        fields = _read_voice(check, raw)
    if check.problems:
        raise InvalidContent(check.problems)

    result = copy.deepcopy(dict(document))
    if section in ITEM_SECTIONS:
        taken = all_ids(document)
        stored = []
        for item in items:
            item_id = item.pop("id")
            before = before_items.get(item_id)
            if before is None:
                item_id = _fresh_id(make_id, taken)
                source = typed_source(username)
            elif _content(section, before) == _content(section, item):
                source = copy.deepcopy(before["source"])
            else:
                source = _edited_source(before.get("source"), username)
            stored.append({"id": item_id, **item, "source": source})
        result[section] = stored
    elif section == VOICE:
        result[section] = fields
    else:
        result[section] = {**fields, "sources": _block_sources(fields, document[section], username)}
    return result


def _content(section: str, item: Mapping) -> tuple:
    return tuple(json.dumps(item.get(key), ensure_ascii=False) for key in _ITEM_CONTENT[section])


# --- What the AI is given, and how big it is --------------------------------


def context_product(product: Mapping) -> dict:
    """One product as the AI would see it, before any filtering (15.4)."""
    entry = {key: product[key] for key in ("name", "category", "price", "description") if product.get(key)}
    if product.get("restricted") == HEALTH:
        entry["no_health_claims"] = True
    return entry


def context_data(document: Mapping) -> dict:
    """15.4's `context_data` with nothing filtered out.

    Every product is there, in the document's order, with its category and
    description; `never_mention` has all five. Ids and sources are never in it.
    CHAT-TASK-224 filters this; the size below is counted on it.
    """
    data: dict = {}
    voice = document[VOICE]
    if voice.get("name"):
        data["assistant_name"] = voice["name"]
    company = {key: document[COMPANY][key] for key in _BLOCK_FIELDS[COMPANY] if document[COMPANY].get(key)}
    if company:
        data["company"] = company
    hours = document[HOURS]
    opening = {name: hours[key] for key, name in (("regular", "regular"), ("holidays", "public_holidays"))
               if hours.get(key)}
    if opening:
        data["opening_hours"] = opening
    if document[PRODUCTS]:
        data["products"] = [context_product(product) for product in document[PRODUCTS]]
    for section, keys in ((FAQ, ("question", "answer")), (POLICIES, ("title", "text"))):
        if document[section]:
            data[section] = [{key: item[key] for key in keys} for item in document[section]]
    if voice.get("handover_topics"):
        data["always_hand_over"] = list(voice["handover_topics"])
    data["never_mention"] = [*NEVER_MENTION_ALWAYS, *NEVER_MENTION_UNLESS_OPENED.values()]
    return data


def size_bytes(document: Mapping) -> int:
    """UTF-8 bytes of the unfiltered context_data, dumped as llm.py dumps it."""
    return len(json.dumps(context_data(document), ensure_ascii=False).encode("utf-8"))


def too_large_to_save(document: Mapping) -> bool:
    return size_bytes(document) > DRAFT_LIMIT_BYTES


def too_large_to_publish(document: Mapping) -> bool:
    return size_bytes(document) > PUBLISH_LIMIT_BYTES


# --- The difference between two documents -----------------------------------


def diff(before: Mapping, after: Mapping) -> dict:
    """What changed from `before` to `after`; empty when nothing did (15.2).

    Sources and order are not compared. Items pair by id first: a pair whose
    content differs is changed. Of the rest, one left over on each side with the
    very same content cancel out; what still remains is added or removed. Each
    item section that differs gives the ids under "added", "removed", "changed";
    each other section gives the names of the fields under "changed".
    """
    result: dict = {}
    for section in ITEM_SECTIONS:
        old = list(before[section])
        new = list(after[section])
        old_ids = {item["id"] for item in old}
        new_ids = {item["id"] for item in new}
        old_by_id = {item["id"]: item for item in old}
        changed = [item["id"] for item in new if item["id"] in old_by_id
                   and _content(section, item) != _content(section, old_by_id[item["id"]])]
        left = [item for item in old if item["id"] not in new_ids]
        added = []
        for item in new:
            if item["id"] in old_ids:
                continue
            twin = next((o for o in left if _content(section, o) == _content(section, item)), None)
            if twin is None:
                added.append(item["id"])
            else:
                left.remove(twin)
        removed = [item["id"] for item in left]
        if added or removed or changed:
            result[section] = {"added": added, "removed": removed, "changed": changed}
    for section, keys in _BLOCK_FIELDS.items():
        changed = [key for key in keys if before[section].get(key) != after[section].get(key)]
        if changed:
            result[section] = {"changed": changed}
    return {section: result[section] for section in SECTIONS if section in result}


# --- Names that look restricted (15.3) --------------------------------------

TOBACCO = "tobacco"
LIQUOR = "alcohol"
MEDICINE = "medicine"
HEALTH_PRODUCT = "health"

# Section 12.1's list. A word with a Latin letter in it must stand as a whole
# word; the others are looked for as they are.
RESTRICTED_WORDS = {
    TOBACCO: (
        "香烟", "烟草", "卷烟", "雪茄", "电子烟", "烟弹", "烟油", "尼古丁",
        "cigar", "cigarette", "cigarettes", "tobacco", "vape", "rokok", "nicotine", "shisha",
    ),
    LIQUOR: (
        "酒", "五粮液", "茅台", "嘉士伯", "威士忌", "白兰地", "伏特加", "香槟",
        "beer", "beers", "wine", "wines", "whisky", "whiskey", "vodka", "brandy", "gin", "rum",
        "tequila", "cognac", "liquor", "sake", "soju", "stout", "lager", "champagne", "arak", "bir",
        "umeshu", "hua diao", "wu liang ye", "carlsberg", "heineken", "guinness",
    ),
    MEDICINE: (
        "处方", "药", "止痛", "止咳",
        "ubat", "syrup", "antibiotic", "inhaler", "ointment", "medicated", "eye drops", "panadol",
        "paracetamol", "ibuprofen", "amoxicillin",
    ),
    HEALTH_PRODUCT: (
        "奶粉", "保健", "维他命", "维生素", "益生菌", "胶原蛋白饮", "燕窝", "鱼油", "鸡精", "葡萄糖胺", "钙片",
        "formula", "supplement", "vitamin", "multivitamin", "multivitamins", "probiotic", "growing up milk",
        "essence of chicken", "glucosamine", "calcium", "fish oil", "suplemen", "susu",
    ),
}
# Taken out of a name before it is looked at: herbs and herbal dishes are no medicine.
_NOT_MEDICINE = ("药材", "药膳")
_LATIN = re.compile(r"[a-z]")


def _word_pattern(word: str) -> str:
    if _LATIN.search(word) is None:
        return re.escape(word)
    return r"(?<![a-z])" + r"\s+".join(re.escape(part) for part in word.split()) + r"(?![a-z])"


_RESTRICTED_PATTERNS = {
    kind: re.compile("|".join(_word_pattern(word) for word in words)) for kind, words in RESTRICTED_WORDS.items()
}
# The restriction that answers each kind found; tobacco has none that can be stored.
_ANSWERS = {LIQUOR: ALCOHOL, MEDICINE: OTC_MEDICINE, HEALTH_PRODUCT: HEALTH}


def name_kinds(name: str) -> frozenset[str]:
    """The kinds of restricted words in a product's name."""
    text = unicodedata.normalize("NFKC", name).lower()
    for word in _NOT_MEDICINE:
        text = text.replace(word, "")
    return frozenset(kind for kind, pattern in _RESTRICTED_PATTERNS.items() if pattern.search(text))


def should_ask(restricted: object, kinds: Iterable[str]) -> bool:
    """Whether the supervisor must look at a product whose name has `kinds`.

    Only the strictest tier found counts: tobacco; then alcohol and medicine;
    then milk powder and supplements. A restriction answering that tier is left
    alone; tobacco is always asked about.
    """
    kinds = frozenset(kinds)
    if TOBACCO in kinds:
        return True
    for tier in ((LIQUOR, MEDICINE), (HEALTH_PRODUCT,)):
        found = kinds.intersection(tier)
        if found:
            return restricted not in {_ANSWERS[kind] for kind in found}
    return False


def fingerprint(product: Mapping) -> str:
    """What "seen" is kept against: the name, category, description and restriction."""
    values = [product["name"], product["category"], product["description"], product["restricted"]]
    text = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def unseen_suspects(products: Iterable[Mapping], seen: Mapping[str, str],
                    found: Mapping[str, Iterable[str]] | None = None) -> list[str]:
    """Ids of the products that look restricted and were not seen as they are now.

    `seen` is id to fingerprint. `found` is id to the kinds something other than
    the name list recognised (the AI, section 13's task 11b); it adds to the name's.
    """
    found = found or {}
    suspects = []
    for product in products:
        kinds = name_kinds(product["name"]) | frozenset(found.get(product["id"], ()))
        if should_ask(product["restricted"], kinds) and seen.get(product["id"]) != fingerprint(product):
            suspects.append(product["id"])
    return suspects


def unset_products(products: Iterable[Mapping]) -> list[str]:
    """Ids of the products whose restriction is not chosen yet."""
    return [product["id"] for product in products if product["restricted"] == UNSET]
