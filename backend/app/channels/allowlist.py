"""Whom a channel's AI answers (CHAT-TASK-018).

DESIGN.md section 3, the allowlist, and SCHEMA_PHASE0.md section 3.4: each
channel's `reply_scope` is nobody, listed or everyone, and `reply_numbers` --
digit strings -- counts only while it is listed (section 4.2, example 8). A
customer the channel does not answer is left whole to a colleague; the webhook
asks `answers` before anything is done with the message.

A pure function: it reads neither the database nor the settings, only the
channel it is given. Any scope it does not know answers nobody.
"""
from __future__ import annotations

import re

# Values of channel.reply_scope (app.tenancy.models.REPLY_SCOPES).
LISTED = "listed"
EVERYONE = "everyone"

_NOT_A_DIGIT = re.compile(r"[^0-9]")


def answers(channel, number) -> bool:
    """Whether the AI answers `number` on `channel`.

    Everyone is answered whatever the number, none included: a customer may
    have hidden theirs. Listed answers a number whose digits are exactly one of
    the list's -- not a prefix or a suffix of one -- and never a number that is
    missing or not a string. Every other scope answers nobody.
    """
    scope = channel.reply_scope
    if scope == EVERYONE:
        return True
    if scope != LISTED or not isinstance(number, str):
        return False
    digits = _NOT_A_DIGIT.sub("", number)
    if not digits:
        return False
    return any(digits == listed for listed in channel.reply_numbers)
