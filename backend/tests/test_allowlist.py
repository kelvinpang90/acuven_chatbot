"""Whom a channel's AI answers (CHAT-TASK-018): `app.channels.allowlist.answers`.

DESIGN.md section 3, the allowlist; SCHEMA_PHASE0.md section 3.4 and section
4.2, example 8. Every number is a short example.
"""
from pathlib import Path

import pytest

from app.channels import allowlist
from app.tenancy import resolve

LISTED = "60123450001"
OTHER = "6591234567"


def _channel(reply_scope, reply_numbers=()) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=1,
        phone_number_id="3000000301",
        status="active",
        tenant_id=1,
        tenant_slug="acme",
        tenant_status="active",
        app_id="1000000301",
        business_token="demo-token",
        app_secret="demo-secret",
        reply_scope=reply_scope,
        reply_numbers=tuple(reply_numbers),
    )


# --- everyone


@pytest.mark.parametrize("number", [LISTED, OTHER, "+60 12-345 0001", "", None, 60123450001, "MY.1000000001"])
def test_everyone_is_answered_whatever_the_number(number):
    assert allowlist.answers(_channel("everyone"), number) is True


def test_everyone_ignores_the_list():
    assert allowlist.answers(_channel("everyone", [OTHER]), LISTED) is True


# --- listed


def test_listed_answers_a_number_on_the_list():
    channel = _channel("listed", [OTHER, LISTED])

    assert allowlist.answers(channel, LISTED) is True
    assert allowlist.answers(channel, OTHER) is True


def test_listed_does_not_answer_a_number_off_the_list():
    assert allowlist.answers(_channel("listed", [LISTED]), OTHER) is False


@pytest.mark.parametrize("number", ["+60123450001", "+60 12-345 0001", " 60123450001 ", "(60) 123 450 001"])
def test_listed_compares_the_digits_only(number):
    assert allowlist.answers(_channel("listed", [LISTED]), number) is True


@pytest.mark.parametrize(
    "number",
    [LISTED[:-1], LISTED[1:], LISTED + "9", "9" + LISTED, LISTED + LISTED],
    ids=["prefix", "suffix", "longer at the end", "longer at the start", "twice"],
)
def test_a_part_or_an_extension_of_a_listed_number_is_not_on_the_list(number):
    assert allowlist.answers(_channel("listed", [LISTED]), number) is False


@pytest.mark.parametrize("number", ["", None, "+", " - ", 60123450001, ["60123450001"], "MY.1000000001"])
def test_listed_answers_no_missing_or_odd_number_and_does_not_raise(number):
    assert allowlist.answers(_channel("listed", [LISTED]), number) is False


def test_an_empty_list_answers_nobody():
    assert allowlist.answers(_channel("listed"), LISTED) is False
    assert allowlist.answers(_channel("listed"), "") is False


# --- nobody, and every other scope


def test_nobody_is_answered_even_on_the_list():
    """SCHEMA_PHASE0.md section 4.2, example 8: the list counts only while the scope is listed."""
    assert allowlist.answers(_channel("nobody", [LISTED]), LISTED) is False


@pytest.mark.parametrize("scope", ["nobody", None, "", "Everyone", "EVERYONE", "all", "*", "listed "])
@pytest.mark.parametrize("number", [LISTED, "", None])
def test_any_other_scope_answers_nobody(scope, number):
    assert allowlist.answers(_channel(scope, [LISTED]), number) is False


def test_a_channel_built_without_a_scope_answers_nobody():
    channel = resolve.ResolvedChannel(
        id=1,
        phone_number_id="3000000301",
        status="active",
        tenant_id=1,
        tenant_slug="acme",
        tenant_status="active",
        app_id="1000000301",
        business_token="demo-token",
        app_secret="demo-secret",
    )

    assert allowlist.answers(channel, LISTED) is False


# --- a pure function


def test_the_allowlist_imports_neither_the_database_nor_the_settings():
    source = Path(allowlist.__file__).read_text(encoding="utf-8")
    imports = [line for line in source.splitlines() if line.lstrip().startswith(("import ", "from "))]

    assert imports
    for line in imports:
        for name in ("app", "sqlalchemy", "pymysql", "redis"):
            assert name not in line.split()[1].split(".")
