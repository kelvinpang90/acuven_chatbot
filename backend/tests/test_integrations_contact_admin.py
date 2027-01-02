"""The rules of the contact commands that need no database (CHAT-TASK-239).

DESIGN_CONTACT_FORM.md 7 and 12.11: what `find` reads from standard input, the
reason `show` and `delete` take, the invocation ids, and when a ref is not
listed. Against the database: test_integrations_contact_admin_db.py.
"""
import pytest

from app.integrations import contact_admin, contacts
from app.tenancy import service

PHONE = "+60123456789"
EMAIL = "Tan.Demo@Example.com"


def _refused(line) -> str:
    with pytest.raises(service.Refused) as refused:
        contact_admin.read_query(line)
    return str(refused.value)


# --- what find reads


@pytest.mark.parametrize(
    "written",
    ["012-345 6789", "0123456789", "60123456789", "+60 12-345 6789", "(012) 345.6789", "０１２３４５６７８９", " +60123456789 "],
)
def test_a_phone_is_tidied_as_the_form_tidies_it(written):
    query = contact_admin.read_query(f'{{"phone": "{written}"}}')

    assert (query.field, query.value) == (contact_admin.PHONE, PHONE)


def test_an_email_is_kept_as_written_and_compared_without_regard_to_case():
    query = contact_admin.read_query(f'{{"email": " {EMAIL} "}}')

    assert (query.field, query.value) == (contact_admin.EMAIL, EMAIL)


@pytest.mark.parametrize(
    ("key", "value"),
    [("subject", "member-green-tree"), ("ref", "ENQ-2027-0001"), ("invocation_id", "0a1b2c3d-0000-4000-8000-000000000001")],
)
def test_a_member_ref_or_invocation_id_is_taken_as_written(key, value):
    query = contact_admin.read_query(f'{{"{key}": "{value}"}}\n')

    assert (query.field, query.value) == (key, value)


@pytest.mark.parametrize(
    ("line", "says"),
    [
        ("", "nothing to find"),
        ("\n", "nothing to find"),
        ('"0123456789"', "not a JSON object"),
        ("0123456789", "not JSON"),
        ('{"phone": "0123456789"', "not JSON"),
        ('["phone", "0123456789"]', "not a JSON object"),
        ("{}", "0 keys"),
        ('{"phone": "0123456789", "email": "tan@example.com"}', "2 keys"),
        ('{"phone": "0123456789", "phone": "0123456780"}', "2 keys"),
        ('{"0123456789": "phone"}', "a key it does not take"),
        ('{"phone": 123456789}', "not text"),
        ('{"phone": "  "}', "is empty"),
        ('{"phone": "6591234567"}', "not written as the form takes one"),
        ('{"email": "tan at example.com"}', "not written as the form takes one"),
        ('{"ref": "' + "R" * 101 + '"}', "at most 100"),
        ('{"invocation_id": "' + "a" * 37 + '"}', "at most 36"),
    ],
)
def test_what_is_not_one_line_of_one_key_is_refused_without_quoting_it(line, says):
    message = _refused(line)

    assert says in message
    for given in ("0123456789", "0123456780", "6591234567", "tan@example.com", "tan at example.com", "R" * 101):
        assert given not in message


def test_a_query_shows_only_its_field():
    query = contact_admin.read_query('{"phone": "012-345 6789"}')

    assert repr(query) == "Query(phone)"
    assert PHONE not in repr(query) and "6789" not in repr(query)


# --- the reason


@pytest.mark.parametrize(
    "reason",
    [
        "Customer asked on 2026-12-31 to delete it",
        "Ticket 42: erase request",
        "  PDPA request, ticket 123456  ",
        "asked 2026-12-31, again 2027-01-02",
        "请求删除",
    ],
)
def test_a_reason_on_one_line_without_a_phone_or_email_is_taken_without_surrounding_spaces(reason):
    assert contact_admin.check_reason(reason) == reason.strip()


@pytest.mark.parametrize(
    ("reason", "says"),
    [
        (None, "required"),
        ("   ", "required"),
        ("ab", "3 to 200"),
        ("x" * 201, "3 to 200"),
        ("first line\nsecond line", "one line"),
        ("tab\there", "one line"),
        ("line break", "one line"),
        ("asked by tan@example.com", "@"),
        ("asked by tan＠example.com", "@"),
        ("call 0123456789 back", "7 digits"),
        ("call 012-345 6789 back", "7 digits"),
        ("call 012 - 345 - 6789 back", "7 digits"),
        ("call １２３４５６７ back", "7 digits"),
        ("ticket 1234567", "7 digits"),
        ("on 2026-12-31 1234", "7 digits"),
        ("not a date 2026-13-31", "7 digits"),
    ],
)
def test_a_reason_that_could_carry_a_phone_or_email_is_refused_without_quoting_it(reason, says):
    with pytest.raises(service.Refused, match=says) as refused:
        contact_admin.check_reason(reason)

    if isinstance(reason, str) and reason.strip() and len(reason) <= 200:
        assert reason not in str(refused.value)


# --- the invocation ids


def test_invocation_ids_are_taken_once_each_in_the_order_given():
    assert contact_admin.check_invocation_ids(["b", " a ", "b", "a"]) == ("b", "a")


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ([], "once for each"),
        (None, "once for each"),
        (["  "], "required"),
        (["a" * 37], "at most 36"),
        (["a\nb"], "at most 36"),
        ([f"id-{number}" for number in range(51)], "at most 50"),
    ],
)
def test_invocation_ids_none_too_long_or_too_many_are_refused(given, says):
    with pytest.raises(service.Refused, match=says):
        contact_admin.check_invocation_ids(given)


def test_fifty_invocation_ids_and_repeats_beyond_them_are_taken():
    given = [f"id-{number}" for number in range(50)]

    assert contact_admin.check_invocation_ids(given + given) == tuple(given)


# --- when a ref is not listed


MALAYSIAN = contacts.Contact(name="Chen", phone="+60123456789", email=None, address=None)
FOREIGN = contacts.Contact(name="Lim", phone="+6591234567", email=None, address=None)
BY_EMAIL = contacts.Contact(name="Tan", phone=None, email="Tan.Demo@Example.com", address=None)


@pytest.mark.parametrize(
    ("ref", "contact", "holds"),
    [
        ("ENQ-0123456789", MALAYSIAN, True),
        ("C:12-345-6789", MALAYSIAN, True),
        ("60123456789", MALAYSIAN, True),
        ("ENQ-2027-0001", MALAYSIAN, False),
        ("ENQ-12345678", MALAYSIAN, False),
        ("SG.6591234567", FOREIGN, True),
        ("SG.91234567", FOREIGN, False),
        ("tan.demo@example.com", BY_EMAIL, True),
        ("TAN.DEMO@EXAMPLE.COM-1", BY_EMAIL, True),
        ("ENQ-2027-0001", BY_EMAIL, False),
    ],
)
def test_a_ref_holding_the_phone_or_the_email_is_not_listed(ref, contact, holds):
    assert contact_admin.holds_phone_or_email(ref, contact) is holds
