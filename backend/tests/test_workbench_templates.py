"""Registering and disabling a channel's templates, without a database (CHAT-TASK-073).

DESIGN_WORKBENCH.md 0.4 sections 5.12, 9 and 10, and D-16. How a body is tidied
and its placeholders counted, and what is refused before the database is
touched, are judged here; every operation on the database is in
test_workbench_templates_db.py.
"""
import pytest

from app.tenancy import service
from app.tenancy.models import REMINDER_PURPOSES
from app.workbench import templates

REMINDER_BODY = "「{{1}}」有新的对话在排队，请到工作台查看。请勿回复此消息。"
ARGUMENTS = {
    "actor": "kelvin",
    "reason": "approved by Meta on 16 December",
    "phone_number_id": "111",
    "purpose": "queue_reminder",
    "name": "queue_waiting_zh",
    "language": "zh_CN",
    "body": REMINDER_BODY,
}
DISABLE_ARGUMENTS = {key: ARGUMENTS[key] for key in ("actor", "reason", "phone_number_id", "name", "language")}


class Untouched:
    """A connection a refusal must never reach."""

    def execute(self, *args, **kwargs):
        raise AssertionError("the database was touched")


def _refused(kind, **overrides):
    with pytest.raises(templates.TemplateRefused) as refused:
        templates.add(Untouched(), **{**ARGUMENTS, **overrides})
    assert refused.value.kind == kind
    assert isinstance(refused.value, service.Refused)
    return str(refused.value)


# -- tidying the body ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("Hello {{1}}", "Hello {{1}}"),
        ("﻿Hello {{1}}", "Hello {{1}}"),
        ("﻿  Hello {{1}}\r\n\r\n", "Hello {{1}}"),
        ("Line one\r\nLine two\rLine three\n", "Line one\nLine two\nLine three"),
        ("\n\t Hello　\n", "Hello"),
        # Only a leading mark is dropped; whitespace inside is kept.
        ("Hello﻿  there", "Hello﻿  there"),
    ],
)
def test_the_body_is_tidied_before_it_is_judged(given, stored):
    assert templates.tidy_body(given) == stored


def test_the_tidied_body_is_what_is_kept():
    body = templates.check_body("﻿  Dear {{1}},\r\nyour order {{2}} is ready.\r\n")

    assert body == templates.Body("Dear {{1}},\nyour order {{2}} is ready.", 2)


@pytest.mark.parametrize("given", ["", "   ", "﻿", "﻿ \r\n\t", "\r\n\r\n"])
def test_an_empty_body_is_refused(given):
    assert "empty" in _refused(templates.INVALID_BODY, body=given)


def test_a_body_is_at_most_1024_characters_as_python_counts_them():
    # 1024 characters, each three bytes in UTF-8: Python's length, not the bytes.
    longest = "{{1}}" + "排" * (templates.MAX_BODY_CHARS - 5)
    assert templates.check_body(longest).text == longest
    assert templates.check_body(f"  {longest}\n").text == longest

    assert "1025" in _refused(templates.INVALID_BODY, body=longest + "队")


@pytest.mark.parametrize("given", [None, 7, b"Hello {{1}}"])
def test_a_body_that_is_not_text_is_refused(given):
    _refused(templates.INVALID_BODY, body=given)


# -- counting the placeholders -------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "slots"),
    [
        ("No parameters at all.", 0),
        ("Hello {{1}}", 1),
        ("{{1}} and {{1}} again", 1),
        ("{{2}} before {{1}}", 2),
        ("{{1}}{{2}}{{3}}", 3),
        ("{{1}}, {{2}}, {{3}}, {{1}}", 3),
        # A single brace is text.
        ("a { b } c {{1}} {", 1),
        ("{x} and }y{ and {{1}}", 1),
        ("} {{1}} {", 1),
        ("".join(f"{{{{{n}}}}}" for n in range(1, 11)), 10),
    ],
)
def test_the_parameters_are_counted_from_the_placeholders(body, slots):
    assert templates.count_slots(body) == slots


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ("Hello {{2}}", "skip {{1}}"),
        ("{{1}} and {{3}}", "skip {{2}}"),
        ("{{1}} {{7}}", "skip {{2}}, {{3}}, {{4}}, {{5}}, {{6}}"),
        ("{{1}} {{99999999999999999999}}", "and more"),
        ("Hello {{0}}", "numbered 0"),
        ("Hello {{00}}", "numbered 0"),
        ("Hello {{01}}", "leading 0"),
        ("Hello {{ 1 }}", "spaces"),
        ("Hello {{1 }}", "spaces"),
        ("Hello {{\t1}}", "spaces"),
        ("Hello {{name}}", "not a number"),
        ("Hello {{1a}}", "not a number"),
        ("Hello {{-1}}", "not a number"),
        ("Hello {{１}}", "not a number"),
        ("Hello {{}}", "nothing in it"),
        ("Hello {{1}} {{", "{{ that is not part of a placeholder"),
        ("Hello }} {{1}}", "}} that is not part of a placeholder"),
        ("Hello {{1}", "{{ that is not part of a placeholder"),
        ("Hello {1}}", "}} that is not part of a placeholder"),
        ("{{a{b}} {{1}}", "not part of a placeholder"),
        ("Hello {{{1}}}", "3 times in a row"),
        ("Hello {{{1}}", "3 times in a row"),
        ("Hello {{1}}}", "3 times in a row"),
        ("Hello {{{{1}}}}", "4 times in a row"),
        ("{{1}} {{{ text", "3 times in a row"),
    ],
)
def test_a_wrong_placeholder_is_refused_not_taken_as_text(body, says):
    with pytest.raises(templates.TemplateRefused) as refused:
        templates.count_slots(body)

    assert refused.value.kind == templates.INVALID_BODY
    assert says in str(refused.value)
    # And so is the whole template, before the database.
    _refused(templates.INVALID_BODY, purpose="agent_reply", body=body)


@pytest.mark.parametrize("purpose", ["queue_reminder", "timeout_reminder"])
@pytest.mark.parametrize("body", ["No group named.", "{{1}} and {{2}}", "{{1}}{{2}}{{3}}"])
def test_a_reminder_takes_the_group_name_alone(purpose, body):
    assert "exactly 1" in _refused(templates.INVALID_SLOTS, purpose=purpose, body=body)


@pytest.mark.parametrize("purpose", ["queue_reminder", "timeout_reminder"])
def test_a_reminder_with_its_one_placeholder_repeated_is_one_parameter(purpose):
    assert templates.check_slots(purpose, templates.count_slots("{{1}} waits; see {{1}}")) == 1


@pytest.mark.parametrize("body", ["Somebody waits.", "{{1}} waits.", "{{1}} {{2}} {{3}}"])
def test_a_waiting_customer_takes_the_digits_and_the_count(body):
    says = _refused(templates.INVALID_SLOTS, purpose="person_waiting", body=body)

    assert "exactly 2 parameters: {{1}}, the last four digits" in says and "{{2}}, how many" in says
    assert templates.check_slots("person_waiting", templates.count_slots("{{1}} waits, {{2}} in all")) == 2


def test_every_reminder_says_what_its_parameters_are():
    assert set(templates.REMINDER_SLOTS) == set(REMINDER_PURPOSES)


def test_an_agent_reply_takes_up_to_ten_parameters():
    assert templates.check_slots("agent_reply", 0) == 0
    assert templates.check_slots("agent_reply", 10) == 10
    eleven = "".join(f"{{{{{n}}}}}" for n in range(1, 12))

    assert "at most 10" in _refused(templates.INVALID_SLOTS, purpose="agent_reply", body=eleven)


# -- the other values ----------------------------------------------------------------


@pytest.mark.parametrize("purpose", ["", "marketing", "Agent_reply", "agent_reply ", None])
def test_the_purpose_is_one_of_those_there_are(purpose):
    _refused(templates.INVALID_PURPOSE, purpose=purpose)


@pytest.mark.parametrize("name", ["a", "queue_waiting_2", "0", "_", "x" * 512])
def test_a_name_as_meta_has_it_is_taken(name):
    assert templates.check_name(name) == name


@pytest.mark.parametrize(
    "name", ["", "Queue_waiting", "queue-waiting", "queue waiting", " queue", "排队", "queue.waiting", "x" * 513, None]
)
def test_a_name_meta_would_not_have_is_refused(name):
    _refused(templates.INVALID_NAME, name=name)


@pytest.mark.parametrize("language", ["en", "ms", "fil", "zh_CN", "en_US", "pt_BR"])
def test_a_language_as_meta_has_it_is_taken(language):
    assert templates.check_language(language) == language


@pytest.mark.parametrize(
    "language", ["", "e", "english", "EN", "zh_cn", "zh-CN", "zh_CHN", "zh_", "en_US ", "en_U", None]
)
def test_a_language_meta_would_not_have_is_refused(language):
    _refused(templates.INVALID_LANGUAGE, language=language)


@pytest.mark.parametrize("reason", ["", "   ", "\n", None, 7])
def test_a_reason_is_required(reason):
    assert "reason" in _refused(templates.INVALID_REASON, reason=reason)
    with pytest.raises(templates.TemplateRefused):
        templates.disable(Untouched(), **{**DISABLE_ARGUMENTS, "reason": reason})


@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_an_actor_is_required(actor):
    assert "actor" in _refused(templates.INVALID_ACTOR, actor=actor)


@pytest.mark.parametrize("phone_number_id", ["", "+111", "1a", "9" * 33, 111, None])
def test_a_phone_number_id_is_digits(phone_number_id):
    assert "phone_number_id" in _refused(templates.INVALID_CHANNEL, phone_number_id=phone_number_id)


@pytest.mark.parametrize(("field", "value"), [("name", "Bad-Name"), ("language", "english")])
def test_disable_checks_the_name_and_language_before_the_database(field, value):
    with pytest.raises(templates.TemplateRefused) as refused:
        templates.disable(Untouched(), **{**DISABLE_ARGUMENTS, field: value})

    assert refused.value.kind == (templates.INVALID_NAME if field == "name" else templates.INVALID_LANGUAGE)


def test_the_reason_is_kept_as_given():
    assert templates.check_reason("  approved  ") == "  approved  "


def test_every_kind_has_its_hint_in_the_command():
    from app.tenancy import cli

    assert set(cli.TEMPLATE_HINTS) == set(templates.KINDS)
