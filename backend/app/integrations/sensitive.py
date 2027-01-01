"""Whether a text holds an identity card number or a bank card number (CHAT-TASK-228).

DESIGN_CONTACT_FORM.md 4 and 12.2. Pure: no database, no network, no clock;
nothing calls this yet. Both functions answer only yes or no, never what was
found or where.

Digits are first read as runs: full-width digits count as ASCII ones, a run has
no digit right before or after it, and between two of its digits there is at
most one space or `-`. A run is then judged whole, so a number with more digits
on either side is not the number.

- An identity card number is `######-##-####`, whatever the date says, or 12
  digits with nothing between them whose first six are a date: only the month
  and the day are looked at, and 29 February is taken, since a two-digit year
  does not say its century. One that starts with `60` is a Malaysian phone.
- A card number is 13 to 19 digits that pass the Luhn check. One that starts
  with `60` is a phone; one of 15 digits is only taken after `34` or `37`, the
  others being handsets' own numbers.

This misses some and wrongly stops a few, by design: an order number that
starts with a date, and an all-digit one that happens to pass the check.
`reference` is checked with `has_dashed_id` alone, because order numbers and
handsets' numbers look like the other two.
"""
from __future__ import annotations

import re

_FULL_WIDTH = str.maketrans("０１２３４５６７８９", "0123456789")
_RUN = re.compile(r"[0-9](?:[ -]?[0-9])*")
_DASHED_ID = re.compile(r"[0-9]{6}-[0-9]{2}-[0-9]{4}")
# 29 February is taken: the year has two digits and no century.
_DAYS_IN_MONTH = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def has_id_or_card(text: str) -> bool:
    """Whether `text` holds an identity card number in either form or a bank card number."""
    return any(_dashed_id(run) or _plain_id(run) or _card(run) for run in _runs(text))


def has_dashed_id(text: str) -> bool:
    """Whether `text` holds an identity card number written `######-##-####`; for `reference`."""
    return any(_dashed_id(run) for run in _runs(text))


def _runs(text: str):
    return (match.group() for match in _RUN.finditer(text.translate(_FULL_WIDTH)))


def _dashed_id(run: str) -> bool:
    return _DASHED_ID.fullmatch(run) is not None


def _plain_id(run: str) -> bool:
    if len(run) != 12 or not run.isdigit() or run.startswith("60"):
        return False
    month, day = int(run[2:4]), int(run[4:6])
    return 1 <= month <= 12 and 1 <= day <= _DAYS_IN_MONTH[month - 1]


def _card(run: str) -> bool:
    digits = run.replace(" ", "").replace("-", "")
    if not 13 <= len(digits) <= 19 or digits.startswith("60"):
        return False
    if len(digits) == 15 and digits[:2] not in ("34", "37"):
        return False
    return _luhn(digits)


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0
