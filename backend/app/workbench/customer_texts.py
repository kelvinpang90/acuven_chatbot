"""What the customer is told on a channel that assigns, and the category menu (CHAT-TASK-064).

DESIGN_WORKBENCH.md 0.4 section 11 and D-19: four lines, in Chinese, English
and Malay, copied word for word. Picked by the customer's language as the
existing lines are (`Localized.pick`): all three, joined, when it is not known.
Who is told which, and when, is the caller's (CHAT-TASK-065, CHAT-TASK-066);
the existing handover line (`services/handover.py`) is left as it is.

The menu (D-13): CHAT-TASK-055's rows as one WhatsApp list message. Its body
is the menu's opening line; each row is titled with the category's name and
keeps the id 055 gave it, so `grouping.category_of_row` reads the category
back; the order is as given. One section, no header. The design gives no words
for the button or the section's title; they are `MENU_BUTTON`, and with the
language unknown `MENU_BUTTON_UNKNOWN` -- the button holds 20 characters, too
few for all three.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from app.services import whatsapp
from app.services.language import EN, MS, ZH, Localized

if TYPE_CHECKING:
    from app.workbench.grouping import MenuRow

# Section 11, row 1: the group set, and a colleague chosen.
ASSIGNED = Localized(
    zh="好的，已为您转给同事，请稍等一下。",
    en="Of course - I've passed you to a colleague, one moment please.",
    ms="Baik, saya telah serahkan kepada rakan sekerja saya, sila tunggu sebentar.",
)
# Row 2: the group set, and in its queue.
QUEUED = Localized(
    zh="好的，已为您转给同事。同事现在不在线，上线后会在这里回复您；这期间您可以继续问我。",
    en=(
        "Of course - I've passed this to a colleague. They're offline right now and will reply here once "
        "they're back; meanwhile you can keep asking me."
    ),
    ms=(
        "Baik, saya telah serahkan kepada rakan sekerja saya. Mereka tiada dalam talian sekarang dan akan "
        "membalas di sini nanti; sementara itu anda boleh terus bertanya kepada saya."
    ),
)
# Row 3: in the queue, and the customer asks for a person again.
STILL_QUEUED = Localized(
    zh="您的对话还在排队，同事上线后会回复您；这期间您可以继续问我。",
    en="You're still in the queue - a colleague will reply once they're online; meanwhile you can keep asking me.",
    ms=(
        "Perbualan anda masih dalam giliran; rakan sekerja saya akan membalas apabila mereka dalam talian. "
        "Sementara itu anda boleh terus bertanya kepada saya."
    ),
)
# Row 4: the category menu's opening line, its body.
MENU_PROMPT = Localized(
    zh="请问您想咨询哪一类？",
    en="Which of these is it about?",
    ms="Pertanyaan anda berkaitan yang mana satu?",
)

# Not the design's: the menu's button and its one section's title.
MENU_BUTTON = Localized(zh="选择", en="Select", ms="Pilih")
# The language unknown. Not `MENU_BUTTON.pick(None)`: all three run past the button's 20 characters.
MENU_BUTTON_UNKNOWN = "选择 Select"


def menu_button(language: str | None) -> str:
    """The menu's button, and its section's title, in `language`; `MENU_BUTTON_UNKNOWN` when it is not known."""
    if language in (EN, MS, ZH):
        return MENU_BUTTON.pick(language)
    return MENU_BUTTON_UNKNOWN


def menu_message(to: str, rows: Sequence[MenuRow], language: str | None) -> dict:
    """The category menu to `to` as a WhatsApp list message: `rows` in their order, one section, no header.

    `rows`: `grouping.menu_rows`, at most `whatsapp.MAX_LIST_ROWS` as
    `grouping.capped` leaves them. No row at all is
    `whatsapp.UnsendableMessage`: Meta refuses a list without one.
    """
    if not rows:
        raise whatsapp.UnsendableMessage("refusing to send a category menu with no category in it")
    button = menu_button(language)
    section = {"title": button, "rows": [whatsapp.list_row(row.id, row.title) for row in rows]}
    return whatsapp.build_interactive_list(to, MENU_PROMPT.pick(language), button, [section])
