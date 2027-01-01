"""A customer's contact details from the form: checked, tidied, stored and masked (CHAT-TASK-229).

DESIGN_CONTACT_FORM.md 4, 8 and 12.2. Pure: no database, no network, no clock;
nothing calls this yet.

- `check_contact` takes what the window sent and the capability's address rule,
  and answers the tidied details, or one code per field that is wrong, every
  such field at once. A body that is not the form's shape at all raises
  `MalformedContact`, apart from the details being wrong.
- `dumps` and `loads` are how the details are kept in `action_contact.contact_enc`:
  JSON with non-ASCII left as it is, so every field filled to its limit with
  four-byte characters still fits the column. `loads` raises `Unreadable` and
  nothing else.
- `masked` is what `contact find` lists. The window gets every field as it is,
  so there is no function for it.
- `answer_ref` is the `ref` of a business system's answer, taken when it is
  written the way SUPPORT_CONTRACT_V1.md 12.4 says, whatever it holds.

No repr, message or code here carries what the customer filled in.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass

from app.integrations.answers import valid_ref
from app.integrations.sensitive import has_id_or_card

# What the capability's `contact.address` says (DESIGN_CONTACT_FORM.md 6).
ADDRESS_NONE = "none"
ADDRESS_OPTIONAL = "optional"
ADDRESS_REQUIRED = "required"
ADDRESS_RULES = (ADDRESS_NONE, ADDRESS_OPTIONAL, ADDRESS_REQUIRED)

# SUPPORT_CONTRACT_V1.md 12.7: Malaysia's states, ISO 3166-2.
STATES = tuple(f"MY-{number:02d}" for number in range(1, 17))
COUNTRY = "MY"

# The codes of DESIGN_CONTACT_FORM.md 8, and the keys they are given under.
REQUIRED = "required"
NEED_ONE = "need_one"
BAD_PHONE = "bad_phone"
BAD_EMAIL = "bad_email"
SENSITIVE = "sensitive"
TOO_LONG = "too_long"
BAD_TEXT = "bad_text"
FIELDS = ("name", "phone", "email", "line1", "line2", "postcode", "city", "state")

ADDRESS_FIELDS = ("line1", "line2", "postcode", "city", "state")
_TOP_FIELDS = ("name", "phone", "email", "address")

MAX_NAME = 60
MAX_PHONE = 40
MAX_EMAIL = 254
MAX_LINE = 100
MAX_CITY = 60
MAX_POSTCODE = 10

_PHONE_WIDE = str.maketrans("０１２３４５６７８９＋", "0123456789+")
_PHONE_GAPS = str.maketrans("", "", " -.()")
_DIGITS = re.compile(r"[0-9]+")
_MALAYSIA = "+60"
# Line and paragraph separators break a single line as a newline does.
_BAD_CATEGORIES = frozenset({"Cc", "Cs", "Zl", "Zp"})


class MalformedContact(ValueError):
    """The body is not the form's shape: not an object, a key it does not have, or a field not text nor null."""


class Unreadable(ValueError):
    """The kept text is not details this module wrote."""


@dataclass(frozen=True, repr=False)
class Address:
    """A Malaysian address; `line2` and `postcode` may be None, `state` is one of `STATES`."""

    line1: str
    line2: str | None
    postcode: str | None
    city: str
    state: str
    country: str = COUNTRY

    def __repr__(self) -> str:
        return "Address(...)"


@dataclass(frozen=True, repr=False)
class Contact:
    """Tidied details: `phone` is `+` and digits, at least one of `phone` and `email` is there."""

    name: str
    phone: str | None
    email: str | None
    address: Address | None

    def __repr__(self) -> str:
        return "Contact(...)"


@dataclass(frozen=True)
class Checked:
    """The tidied details, or the code of each wrong field in the order of `FIELDS`."""

    contact: Contact | None = None
    fields: dict[str, str] | None = None

    @property
    def ok(self) -> bool:
        return self.fields is None


def check_contact(body: object, address_rule: str) -> Checked:
    """`body` as the window's `POST /actions/{id}/contact` sends it, checked against `address_rule`.

    A missing key is null, and a field of blanks is empty. Each wrong field gets
    the first of `bad_text`, `too_long`, `sensitive`, `required` or
    `need_one`, then `bad_phone` or `bad_email`. With the rule `none`, the
    address is dropped whatever it is; with `optional`, one with every cell
    empty is none, and one with any cell filled is checked as `required` is.
    """
    if address_rule not in ADDRESS_RULES:
        raise ValueError("the address rule is none, optional or required")
    raw = _fields(body, _TOP_FIELDS, "the contact")
    problems: dict[str, str] = {}

    name = _text(raw["name"], MAX_NAME, problems, "name", required=True)
    phone = _phone(raw["phone"], problems)
    email = _email(raw["email"], problems)
    if phone is None and email is None and "phone" not in problems and "email" not in problems:
        problems["phone"] = NEED_ONE

    address = None
    if address_rule != ADDRESS_NONE and raw["address"] is not None:
        cells = _fields(raw["address"], ADDRESS_FIELDS, "the address")
        if address_rule == ADDRESS_REQUIRED or any(_blank(cells[key]) is not None for key in ADDRESS_FIELDS):
            address = _address(cells, problems)
    if address_rule == ADDRESS_REQUIRED and address is None and raw["address"] is None:
        address = _address(dict.fromkeys(ADDRESS_FIELDS), problems)

    if problems:
        return Checked(fields={key: problems[key] for key in FIELDS if key in problems})
    return Checked(contact=Contact(name=name, phone=phone, email=email, address=address))


def dumps(contact: Contact) -> str:
    """The details as the text encrypted into `contact_enc`; non-ASCII is not escaped."""
    address = contact.address
    kept = {
        "name": contact.name,
        "phone": contact.phone,
        "email": contact.email,
        "address": None if address is None else {
            "line1": address.line1, "line2": address.line2, "postcode": address.postcode,
            "city": address.city, "state": address.state, "country": address.country,
        },
    }
    return json.dumps(kept, ensure_ascii=False, separators=(",", ":"))


def loads(text: object) -> Contact:
    """The details `dumps` wrote; raises `Unreadable`, and nothing else, for anything other."""
    if not isinstance(text, str):
        raise Unreadable("the kept contact is not text")
    try:
        kept = json.loads(text)
    except (ValueError, RecursionError):
        raise Unreadable("the kept contact is not JSON") from None
    if not (isinstance(kept, dict) and set(kept) == set(_TOP_FIELDS)):
        raise Unreadable("the kept contact is not the shape this module writes")
    name, phone, email = _kept(kept["name"], False), _kept(kept["phone"], True), _kept(kept["email"], True)
    if phone is None and email is None:
        raise Unreadable("the kept contact has neither a phone nor an email")
    address = None
    if kept["address"] is not None:
        cells = kept["address"]
        if not (isinstance(cells, dict) and set(cells) == {*ADDRESS_FIELDS, "country"}):
            raise Unreadable("the kept address is not the shape this module writes")
        address = Address(
            line1=_kept(cells["line1"], False), line2=_kept(cells["line2"], True),
            postcode=_kept(cells["postcode"], True), city=_kept(cells["city"], False),
            state=_kept(cells["state"], False), country=_kept(cells["country"], False),
        )
        if address.state not in STATES or address.country != COUNTRY:
            raise Unreadable("the kept address is not a Malaysian one")
    return Contact(name=name, phone=phone, email=email, address=address)


def masked(contact: Contact) -> dict:
    """What `contact find` lists: the name, the phone and email partly hidden, the address's postcode, city and state."""
    address = contact.address
    return {
        "name": contact.name,
        "phone": None if contact.phone is None else _masked_phone(contact.phone),
        "email": None if contact.email is None else _masked_email(contact.email),
        "address": None if address is None else {
            "postcode": address.postcode, "city": address.city, "state": address.state,
        },
    }


def answer_ref(data: object) -> str | None:
    """The `ref` of an `ok` answer's `data`, or None when there is none or it is not written as 12.4 says."""
    if isinstance(data, dict) and valid_ref(data.get("ref")):
        return data["ref"]
    return None


def _fields(value: object, keys: tuple[str, ...], what: str) -> dict:
    if not isinstance(value, dict):
        raise MalformedContact(f"{what} is not an object")
    if any(key not in keys for key in value):
        raise MalformedContact(f"{what} has a key it does not take")
    fields = {key: value.get(key) for key in keys}
    if any(field is not None and not isinstance(field, str) for key, field in fields.items() if key != "address"):
        raise MalformedContact(f"a field of {what} is neither text nor null")
    return fields


def _bad_text(value: str) -> bool:
    return any(unicodedata.category(char) in _BAD_CATEGORIES for char in value)


def _blank(value: str | None) -> str | None:
    """The value without blanks around it, or None when nothing is left."""
    if value is None:
        return None
    return value.strip() or None


def _text(value: str | None, limit: int, problems: dict, key: str, *, required: bool) -> str | None:
    if value is not None and _bad_text(value):
        problems[key] = BAD_TEXT
        return None
    text = _blank(value)
    if text is not None and len(text) > limit:
        problems[key] = TOO_LONG
    elif text is not None and has_id_or_card(text):
        problems[key] = SENSITIVE
    elif text is None and required:
        problems[key] = REQUIRED
    return text


def _phone(value: str | None, problems: dict) -> str | None:
    if value is not None and _bad_text(value):
        problems["phone"] = BAD_TEXT
        return None
    text = _blank(value)
    if text is None:
        return None
    if len(text) > MAX_PHONE:
        problems["phone"] = TOO_LONG
        return None
    phone = _tidied_phone(text)
    if phone is None:
        problems["phone"] = BAD_PHONE
    return phone


def _tidied_phone(text: str) -> str | None:
    """`+` and digits as DESIGN_CONTACT_FORM.md 4 writes them, or None when it is not a phone's way of writing."""
    plain = text.translate(_PHONE_WIDE).translate(_PHONE_GAPS)
    if plain.startswith("+"):
        digits = plain[1:]
    elif plain.startswith("0"):
        digits = "60" + plain[1:]
    elif plain.startswith("60"):
        digits = plain
    else:
        return None
    if not _DIGITS.fullmatch(digits) or not 8 <= len(digits) <= 15:
        return None
    if digits.startswith("60"):
        national = digits[2:]
        if not 8 <= len(national) <= 10 or national.startswith("0"):
            return None
    return "+" + digits


def _email(value: str | None, problems: dict) -> str | None:
    if value is not None and _bad_text(value):
        problems["email"] = BAD_TEXT
        return None
    text = _blank(value)
    if text is None:
        return None
    if len(text) > MAX_EMAIL:
        problems["email"] = TOO_LONG
        return None
    local, at, domain = text.partition("@")
    if not (text.isascii() and at and local and domain and "@" not in domain and "." in domain
            and not any(char.isspace() for char in text)):
        problems["email"] = BAD_EMAIL
        return None
    return text


def _address(cells: dict, problems: dict) -> Address | None:
    line1 = _text(cells["line1"], MAX_LINE, problems, "line1", required=True)
    line2 = _text(cells["line2"], MAX_LINE, problems, "line2", required=False)
    postcode = _text(cells["postcode"], MAX_POSTCODE, problems, "postcode", required=False)
    city = _text(cells["city"], MAX_CITY, problems, "city", required=True)
    # Not on the list is `required`, however long (DESIGN_CONTACT_FORM.md 8 and 12.2).
    state = cells["state"]
    if state is not None and _bad_text(state):
        problems["state"] = BAD_TEXT
        state = None
    else:
        state = _blank(state)
        if state not in STATES:
            problems["state"] = REQUIRED
    if any(key in problems for key in ADDRESS_FIELDS):
        return None
    return Address(line1=line1, line2=line2, postcode=postcode, city=city, state=state)


def _kept(value: object, nullable: bool) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value or _bad_text(value):
        raise Unreadable("a kept field is not text this module writes")
    return value


def _masked_phone(phone: str) -> str:
    last = phone[-4:]
    if phone.startswith(_MALAYSIA):
        national = phone[len(_MALAYSIA):]
        kept = national[:2] if national.startswith("1") else national[:1]
        return f"{_MALAYSIA} {kept} *** {last}"
    return f"+*** {last}"


def _masked_email(email: str) -> str:
    local, _, domain = email.rpartition("@")
    shown = local[0] if len(local) > 1 else ""
    return f"{shown}***@{domain}"
