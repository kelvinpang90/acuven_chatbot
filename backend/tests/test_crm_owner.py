"""What the CRM may give as a conversation's owner, checked (CHAT-TASK-100).

DESIGN_CRM_LINK.md 0.3 L-3 and 6.1: `store.crm_owner` is the one check of the
owner and its moment, for the answer to an event and for the CRM's notice
alike; `store.set_crm_owner` files the customer's number and BSUID the way
`user_store.identity` does, and with neither left reads nothing. No database
here: the writing itself is `test_crm_owner_db.py`'s.
"""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.conversations import store as conversation_store
from app.tenancy import db as tenancy_db

# The real one: the stand-in store replaces it in every unit test, after collection.
SET_CRM_OWNER = conversation_store.set_crm_owner
NOW = datetime(2026, 12, 19, 16, 0, 0)


@pytest.mark.parametrize(
    "owner_ref",
    [None, "u", "crm-user-0042", "!" * 64, "~", "A1b2:C3/d4"],
    ids=["none", "one", "usual", "sixty-four", "tilde", "punctuation"],
)
def test_an_owner_of_visible_ascii_or_none_passes_as_it_is(owner_ref):
    assert conversation_store.crm_owner(owner_ref, "2026-12-10T08:00:00.123Z")[0] == owner_ref


@pytest.mark.parametrize(
    "owner_ref",
    ["", " ", "crm user", " crm-user", "crm-user\n", "crm-user\t", "x" * 65, "销售", "é", "\x7f", 42, True, ["u"]],
    ids=[
        "empty", "space", "inner-space", "leading-space", "newline", "tab", "too-long", "chinese", "accent",
        "delete", "a-number", "a-bool", "a-list",
    ],
)
def test_any_other_owner_is_refused_without_its_value(owner_ref):
    with pytest.raises(ValueError) as refused:
        conversation_store.crm_owner(owner_ref, "2026-12-10T08:00:00.123Z")
    assert "owner_ref" in str(refused.value)
    if isinstance(owner_ref, str) and owner_ref.strip():
        assert owner_ref.strip() not in str(refused.value)


@pytest.mark.parametrize(
    "owner_set_at, utc",
    [
        ("2026-12-10T08:00:00.123Z", datetime(2026, 12, 10, 8, 0, 0, 123000)),
        ("2026-12-10T16:00:00.123+08:00", datetime(2026, 12, 10, 8, 0, 0, 123000)),
        ("2026-12-10T08:00:00+00:00", datetime(2026, 12, 10, 8, 0, 0)),
        ("2026-12-10T08:00:00.123999Z", datetime(2026, 12, 10, 8, 0, 0, 123000)),
        ("2099-01-01T00:00:00Z", datetime(2099, 1, 1)),
    ],
    ids=["z", "offset", "seconds", "cut-not-rounded", "far-future"],
)
def test_a_moment_with_its_timezone_passes_and_is_kept_in_utc_to_the_millisecond(owner_set_at, utc):
    _, at = conversation_store.crm_owner("u", owner_set_at)
    assert at.tzinfo is not None
    assert conversation_store._crm_moment(at) == utc


@pytest.mark.parametrize(
    "owner_set_at",
    ["2026-12-10T08:00:00.123", "2026-12-10", "yesterday", "", None, 1765353600, "0001-01-01T00:00:00+01:00"],
    ids=["no-timezone", "a-date", "not-iso", "empty", "none", "a-number", "out-of-range"],
)
def test_any_other_moment_is_refused(owner_set_at):
    with pytest.raises(ValueError) as refused:
        conversation_store.crm_owner("u", owner_set_at)
    assert "owner_set_at" in str(refused.value)


def test_a_moment_later_than_now_is_kept_as_it_is():
    later = datetime.now(timezone.utc) + timedelta(days=3)
    _, at = conversation_store.crm_owner("u", later.isoformat())
    assert at == later


@pytest.mark.parametrize(
    "identifiers",
    [(), (None, None), ("", ""), ("not a number", None), (None, "   ")],
    ids=["nothing", "nones", "blanks", "no-digits", "blank-bsuid"],
)
def test_with_nothing_that_files_nothing_is_read_and_nothing_is_written(identifiers):
    with patch.object(tenancy_db, "runtime_engine", side_effect=AssertionError("the database was asked")):
        assert SET_CRM_OWNER(identifiers, "u", datetime(2026, 12, 10, tzinfo=timezone.utc), NOW) is False


def test_the_identifiers_are_filed_as_the_customer_records_are_and_once_each():
    assert conversation_store._filed(["+60 12-345 0100", "60123450100", " MY.7c1e0100 ", None]) == [
        "60123450100",
        "MY.7c1e0100",
    ]


def test_a_moment_without_its_timezone_is_never_written():
    with pytest.raises(ValueError):
        conversation_store._crm_moment(datetime(2026, 12, 10, 8, 0, 0))
