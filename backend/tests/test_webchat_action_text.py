"""The fixed words of a write's card (CHAT-TASK-196): `app.services.webchat_action_text`.

DESIGN_INTEGRATION.md 15.14's table, and the four lines a sentence making a
card is answered with. Each line is held to docs/design/web-chat/COPY.md's
"确认卡与会员身份" section as it is written there, in each of its three languages.
"""
import re
from pathlib import Path

import pytest

from app.services import webchat_action_text as text

COPY = Path(__file__).resolve().parents[2] / "docs" / "design" / "web-chat" / "COPY.md"
LANGUAGES = ("en", "zh", "ms")
_ROW = re.compile(r"^\| `([a-z0-9]+)` \| [^|]* \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$")


def _copy() -> dict[str, dict[str, str]]:
    """COPY.md's card section, by key: each language's line as written."""
    section = COPY.read_text(encoding="utf-8").split("## 确认卡与会员身份", 1)[1]
    lines = {}
    for row in section.splitlines():
        found = _ROW.match(row)
        if found:
            key, en, zh, ms = found.groups()
            lines[key] = {"en": en.strip(), "zh": zh.strip(), "ms": ms.strip()}
    return lines


COPIED = _copy()


def _expected(keys, language) -> str:
    return "\n".join(COPIED[key][language] for key in keys)


def test_the_copy_section_is_read():
    assert {"pending", "ask", "first", "late"} <= set(COPIED)


@pytest.mark.parametrize("key", sorted(text.LINES))
@pytest.mark.parametrize("language", LANGUAGES)
def test_each_line_is_the_copys_word_for_word(key, language):
    assert text.line(key, language) == COPIED[key][language]


# 15.14's table: the status, the code, a member's or not, whether it can be checked again, and the lines filed.
CONFIRMED = [
    ("pending", None, True, False, ("pending", "pending2")),
    ("pending", None, False, False, ("pending", "pending3")),
    ("done", None, True, False, ("done",)),
    ("failed", "CONFLICT", True, False, ("changed", "changed2")),
    ("failed", "NOT_ALLOWED", True, False, ("refused", "refused2")),
    ("failed", None, False, False, ("refused", "refused2")),
    ("unknown", None, True, True, ("unsure", "unsure2")),
    ("unknown", None, True, False, ("unsure", "late")),
    ("unknown", "CLOSED", False, False, ("unsure", "late")),
    ("cancelled", "RISK_CHANGED", True, False, ("changed", "changed2")),
    ("cancelled", "CLOSED", True, False, ("shut", "shut2")),
    ("cancelled", None, False, False, ("cancelled",)),
]


@pytest.mark.parametrize(("status", "code", "member", "can_recheck", "keys"), CONFIRMED)
@pytest.mark.parametrize("language", LANGUAGES)
def test_after_confirm_files_the_tables_lines(status, code, member, can_recheck, keys, language):
    assert text.confirm_keys(status, code, member=member, can_recheck=can_recheck) == keys
    assert text.after_confirm(status, code, member=member, can_recheck=can_recheck, language=language) == _expected(
        keys, language
    )


@pytest.mark.parametrize("status", ["draft", "sending", "approved", "rejected", "lapsed", "expired"])
def test_after_confirm_files_nothing_for_any_other_status(status):
    assert text.after_confirm(status, None, member=True, can_recheck=True, language="en") is None


@pytest.mark.parametrize("language", LANGUAGES)
def test_cancelling_files_cancelled_and_an_expired_card_nothing(language):
    assert text.after_cancel("cancelled", language) == COPIED["cancelled"][language]
    assert text.after_cancel("expired", language) is None
    assert text.after_cancel("sending", language) is None


SEEN = [
    ("approved", ("approved",)),
    ("rejected", ("rejected",)),
    ("lapsed", ("lapsed", "again")),
    ("expired", ("expired", "again")),
]


@pytest.mark.parametrize(("status", "keys"), SEEN)
@pytest.mark.parametrize("language", LANGUAGES)
def test_seen_files_the_results_line(status, keys, language):
    assert text.after_seen(status, language) == _expected(keys, language)


@pytest.mark.parametrize("status", ["done", "failed", "pending", "unknown", "cancelled", "draft"])
def test_seen_files_nothing_for_done_failed_or_any_other(status):
    assert text.after_seen(status, "zh") is None


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_four_a_sentence_is_answered_with(language):
    assert text.ask(language) == COPIED["ask"][language]
    assert text.ask(language, more=True) == _expected(("ask", "one"), language)
    assert text.wait(language) == COPIED["wait"][language]
    assert text.first(language) == COPIED["first"][language]


@pytest.mark.parametrize("language", [None, "", "fr", 3])
def test_a_language_not_the_windows_is_english(language):
    assert text.after_seen("approved", language) == COPIED["approved"]["en"]
    assert text.wait(language) == COPIED["wait"]["en"]


def test_the_top_line_and_its_explanation_are_a_line_break_apart():
    assert text.after_seen("lapsed", "en") == (
        "The request expired before it was approved\nIf you still want this, just ask again."
    )
