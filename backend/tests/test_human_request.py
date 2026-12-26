"""Asking for a person, as both channels judge it, and the web chat's answer (CHAT-TASK-166).

The cases for the judgement itself stay in test_handover.py, where three rounds
of review left them; what is here is that the move kept one rule for both
channels, and that the web chat's fixed line is the one COPY.md signed off.
"""
from pathlib import Path

import pytest

from app.routers import whatsapp_webhook
from app.services import human_request

COPY = Path("docs") / "design" / "web-chat" / "COPY.md"


def _copy_md() -> Path | None:
    """COPY.md in the checkout, looked for rather than assumed: see test_console_routing."""
    for parent in Path(__file__).resolve().parents:
        if (parent / COPY).exists():
            return parent / COPY
    return None


def _human_row() -> dict[str, str]:
    """The `human` row of COPY.md, by the column headers of its table."""
    path = _copy_md()
    if path is None:
        pytest.skip("docs/ is not on this mount, so COPY.md cannot be read")
    header = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            header = None
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
        elif cells[0] == "`human`":
            return dict(zip(header, cells))
    raise AssertionError("COPY.md has no `human` row")


def test_the_web_chat_line_is_the_one_copy_md_signed_off_word_for_word():
    """Read off the table rather than copied into the test, so a change to the
    copy that the code did not follow fails here instead of on a visitor's screen."""
    row = _human_row()
    written = {line for line in row.values()}

    assert human_request.WEB_CHAT_REPLY.en in written
    assert human_request.WEB_CHAT_REPLY.zh in written
    assert human_request.WEB_CHAT_REPLY.ms in written


def test_the_web_chat_line_in_each_language():
    """The same three lines pinned here too, curly apostrophe and all, for a
    mount that does not carry docs/."""
    assert human_request.WEB_CHAT_REPLY.en == (
        "You can talk to our team on WhatsApp. They won’t see this chat there, so please tell them what you need."
    )
    assert human_request.WEB_CHAT_REPLY.zh == (
        "您可以到 WhatsApp 找我们的同事。那边看不到这里的对话，请在那边再说一下您的需求。"
    )
    assert human_request.WEB_CHAT_REPLY.ms == (
        "Anda boleh hubungi pasukan kami di WhatsApp. Mereka tidak nampak sembang ini, "
        "jadi sila beritahu mereka apa yang anda perlukan."
    )


def test_each_language_is_picked_on_its_own():
    assert human_request.WEB_CHAT_REPLY.pick("zh").startswith("您可以到 WhatsApp")
    assert human_request.WEB_CHAT_REPLY.pick("en").startswith("You can talk to our team")
    assert human_request.WEB_CHAT_REPLY.pick("ms").startswith("Anda boleh hubungi")


def test_the_webhook_judges_by_the_same_rule_rather_than_a_copy_of_it():
    """One rule for both channels: a second copy is the one the next round of
    review would forget to fix."""
    assert whatsapp_webhook.asked_for_a_person is human_request.asked_for_a_person
    assert not hasattr(whatsapp_webhook, "HUMAN_REQUEST")
    assert not hasattr(whatsapp_webhook, "NOT_OURS_TO_JUDGE")


@pytest.mark.parametrize(
    "said, asking",
    [
        ("转接人工", True),
        ("can I speak to a human please", True),
        ("nak cakap dengan manusia", True),
        ("你们这是人工智能吗？", False),
        ("你是真人吗？", False),
        ("I want an AI agent for my shop", False),
    ],
)
def test_the_judgement_reads_the_same_as_it_did_in_the_webhook(said, asking):
    assert human_request.asked_for_a_person(said) is asking


def test_spacing_is_folded_before_the_rules_see_it():
    """Line breaks and runs of spaces read as one space, as they always did."""
    assert human_request.asked_for_a_person("can I\n\nspeak   to a   human") is True
