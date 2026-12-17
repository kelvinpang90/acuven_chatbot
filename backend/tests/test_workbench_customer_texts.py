"""What the customer is told on a channel that assigns, and the category menu (CHAT-TASK-064).

Without a database. The four lines are spelt out here again, from
DESIGN_WORKBENCH.md section 11, so a change to either shows.
"""
import pytest

from app.services import handover, whatsapp
from app.workbench import customer_texts, grouping

PHONE = "60123456789"
LANGUAGES = ("zh", "en", "ms", None)

# Section 11, word for word.
SECTION_11 = {
    "ASSIGNED": (
        "好的，已为您转给同事，请稍等一下。",
        "Of course - I've passed you to a colleague, one moment please.",
        "Baik, saya telah serahkan kepada rakan sekerja saya, sila tunggu sebentar.",
    ),
    "QUEUED": (
        "好的，已为您转给同事。同事现在不在线，上线后会在这里回复您；这期间您可以继续问我。",
        "Of course - I've passed this to a colleague. They're offline right now and will reply here once they're"
        " back; meanwhile you can keep asking me.",
        "Baik, saya telah serahkan kepada rakan sekerja saya. Mereka tiada dalam talian sekarang dan akan membalas"
        " di sini nanti; sementara itu anda boleh terus bertanya kepada saya.",
    ),
    "STILL_QUEUED": (
        "您的对话还在排队，同事上线后会回复您；这期间您可以继续问我。",
        "You're still in the queue - a colleague will reply once they're online; meanwhile you can keep asking me.",
        "Perbualan anda masih dalam giliran; rakan sekerja saya akan membalas apabila mereka dalam talian."
        " Sementara itu anda boleh terus bertanya kepada saya.",
    ),
    "MENU_PROMPT": (
        "请问您想咨询哪一类？",
        "Which of these is it about?",
        "Pertanyaan anda berkaitan yang mana satu?",
    ),
}


@pytest.mark.parametrize("name", list(SECTION_11))
def test_the_four_lines_are_section_11s_word_for_word(name):
    line = getattr(customer_texts, name)

    assert tuple(line) == SECTION_11[name]
    assert (line.pick("zh"), line.pick("en"), line.pick("ms")) == SECTION_11[name]


@pytest.mark.parametrize("name", list(SECTION_11))
def test_with_the_language_unknown_all_three_are_given(name):
    assert getattr(customer_texts, name).pick(None) == " / ".join(SECTION_11[name])


def test_the_existing_handover_line_is_unchanged():
    assert tuple(handover.HANDED_OVER_MESSAGE) == (
        "好的，我帮您转接同事，请稍等一下。",
        "Of course - I'm passing you to a colleague now, one moment.",
        "Baik, saya sambungkan anda kepada rakan sekerja saya, sekejap ya.",
    )


def test_the_button_is_the_customers_language_or_two_when_unknown():
    assert [customer_texts.menu_button(language) for language in LANGUAGES] == [
        "选择",
        "Select",
        "Pilih",
        "选择 Select",
    ]
    assert customer_texts.menu_button("fr") == "选择 Select"


def _categories(count: int) -> list[grouping.Category]:
    # The longest names a category may have (D-13), to sit on the title's limit.
    return [grouping.Category(100 + n, f"{n:02d}" + "类" * 22, None, 9) for n in range(count)]


@pytest.mark.parametrize("count", [1, 10])
@pytest.mark.parametrize("language", LANGUAGES)
def test_the_menu_keeps_within_whatsapps_limits(count, language):
    rows = grouping.menu_rows(_categories(count))

    message = customer_texts.menu_message(PHONE, rows, language)

    interactive = message["interactive"]
    assert message["type"] == "interactive"
    assert message["to"] == PHONE
    assert interactive["type"] == "list"
    assert "header" not in interactive
    assert interactive["body"]["text"] == customer_texts.MENU_PROMPT.pick(language)
    assert len(interactive["body"]["text"]) <= whatsapp.MAX_INTERACTIVE_BODY_CHARS
    button = interactive["action"]["button"]
    assert button == customer_texts.menu_button(language)
    assert 0 < len(button) <= whatsapp.MAX_BUTTON_TITLE_CHARS
    [section] = interactive["action"]["sections"]
    assert section["title"] == button
    assert len(section["title"]) <= whatsapp.MAX_ROW_TITLE_CHARS
    assert len(section["rows"]) == count <= whatsapp.MAX_LIST_ROWS
    for row in section["rows"]:
        assert set(row) == {"id", "title"}
        assert len(row["title"]) <= whatsapp.MAX_ROW_TITLE_CHARS
        assert len(row["id"]) <= 200


@pytest.mark.parametrize("count", [1, 10])
def test_the_rows_are_the_categories_in_order_and_read_back_by_055(count):
    categories = _categories(count)

    [section] = customer_texts.menu_message(PHONE, grouping.menu_rows(categories), "en")["interactive"]["action"][
        "sections"
    ]

    assert [row["title"] for row in section["rows"]] == [category.name for category in categories]
    assert [grouping.category_of_row(row["id"]) for row in section["rows"]] == [category.id for category in categories]


def test_a_menu_with_no_row_is_refused():
    with pytest.raises(whatsapp.UnsendableMessage):
        customer_texts.menu_message(PHONE, (), "zh")
