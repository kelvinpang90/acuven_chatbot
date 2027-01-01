"""A customer's contact details: checked, tidied, stored and masked (CHAT-TASK-229).

DESIGN_CONTACT_FORM.md 4, 8, 10 and 12.2; the states are SUPPORT_CONTRACT_V1.md
12.7's and `ref` is written as its 12.4 says.
"""
import json

import pytest

from app.integrations.contacts import (
    ADDRESS_FIELDS,
    ADDRESS_NONE,
    ADDRESS_OPTIONAL,
    ADDRESS_REQUIRED,
    BAD_EMAIL,
    BAD_PHONE,
    BAD_TEXT,
    FIELDS,
    NEED_ONE,
    REQUIRED,
    SENSITIVE,
    STATES,
    TOO_LONG,
    Address,
    Checked,
    Contact,
    MalformedContact,
    Unreadable,
    answer_ref,
    check_contact,
    dumps,
    loads,
    masked,
)
from app.tenancy import vault

ID_NUMBER = "900101-01-1234"
CARD_NUMBER = "4111 1111 1111 1111"   # passes the Luhn check
EMOJI = "😀"                          # four bytes in UTF-8
WIDE_HAN = "𠀀"                       # U+20000, four bytes in UTF-8


def body(**fields):
    base = {"name": "陈美玲", "phone": "012-345 6789", "email": None, "address": None}
    base.update(fields)
    return base


def address(**cells):
    base = {"line1": "12, Jalan Bukit 5", "line2": None, "postcode": "68000", "city": "Ampang", "state": "MY-10"}
    base.update(cells)
    return base


def contact_of(sent, rule=ADDRESS_NONE):
    checked = check_contact(sent, rule)
    assert checked.ok, checked.fields
    return checked.contact


def fields_of(sent, rule=ADDRESS_NONE):
    checked = check_contact(sent, rule)
    assert not checked.ok
    assert checked.contact is None
    return checked.fields


def phone_of(phone):
    return contact_of(body(phone=phone)).phone


# The states and the codes


def test_the_sixteen_states():
    assert STATES == tuple(f"MY-{n:02d}" for n in range(1, 17))
    assert len(set(STATES)) == 16


def test_the_keys_are_the_window_s():
    assert FIELDS == ("name", "phone", "email", "line1", "line2", "postcode", "city", "state")


def test_an_address_rule_that_is_none_of_the_three_is_a_programming_error():
    with pytest.raises(ValueError):
        check_contact(body(), "sometimes")


# The phone


@pytest.mark.parametrize(("sent", "kept"), [
    ("012-345 6789", "+60123456789"),        # example 1
    ("0123456789", "+60123456789"),
    ("(03) 1234 5678", "+60312345678"),
    ("03.1234.5678", "+60312345678"),
    ("60123456789", "+60123456789"),         # `60` in front gets its `+`
    ("+60 12-345 6789", "+60123456789"),
    ("+6591234567", "+6591234567"),
    ("+65 9123 4567", "+6591234567"),
    ("  012-345 6789  ", "+60123456789"),
])
def test_each_way_of_writing_a_phone(sent, kept):
    assert phone_of(sent) == kept


def test_example_1_keeps_the_email_null():
    contact = contact_of(body(phone="012-345 6789", email=None))
    assert contact.phone == "+60123456789"
    assert contact.email is None


def test_example_2_a_foreign_number_without_plus_is_asked_again():
    assert fields_of(body(phone="6591234567")) == {"phone": BAD_PHONE}


@pytest.mark.parametrize(("sent", "kept"), [
    ("０１２-３４５ ６７８９", "+60123456789"),
    ("＋６０１２３４５６７８９", "+60123456789"),
    ("＋65 9123 4567", "+6591234567"),
])
def test_full_width_digits_and_plus_become_ascii(sent, kept):
    assert phone_of(sent) == kept


@pytest.mark.parametrize(("sent", "kept"), [
    ("03-1234567", "+6031234567"),           # Malaysia, shortest: 8 digits after +60
    ("+60 3 1234 567", "+6031234567"),
    ("011-1234 5678", "+601112345678"),      # Malaysia, longest: 10 digits after +60
    ("+60 11 1234 5678", "+601112345678"),
    ("+1234 5678", "+12345678"),             # foreign, shortest: 8 digits
    ("+123 456 789 012 345", "+123456789012345"),   # foreign, longest: 15 digits
])
def test_shortest_and_longest(sent, kept):
    assert phone_of(sent) == kept


@pytest.mark.parametrize("sent", [
    "03-123456",                 # Malaysia: 7 after +60
    "011-12345 6789",            # Malaysia: 11 after +60
    "+60 11 12345 6789",
    "601112345678 9",
    "+1234 567",                 # foreign: 7
    "+123 456 789 012 3456",     # foreign: 16
])
def test_too_short_and_too_long_numbers(sent):
    assert fields_of(body(phone=sent)) == {"phone": BAD_PHONE}


@pytest.mark.parametrize("sent", [
    "12345678",                  # no `+`, `0` or `60` in front
    "+60 012 345 6789",          # `+60` then `0`
    "00123456789",               # `0` then `0`
    "012+3456789",               # `+` not at the front
    "++60123456789",
    "+",
    "0",
    "012 345 678a",
    "012/345 6789",
    "012_345_6789",
    "٠١٢٣٤٥٦٧٨٩",                # other digits than ASCII and full width
    "phone me",
])
def test_not_a_phone(sent):
    assert fields_of(body(phone=sent)) == {"phone": BAD_PHONE}


def test_a_phone_is_at_most_forty_characters_before_it_is_tidied():
    forty = "0" + " " * 30 + "123456789"
    assert len(forty) == 40
    assert phone_of(forty) == "+60123456789"
    assert fields_of(body(phone="0" + " " * 31 + "123456789")) == {"phone": TOO_LONG}


def test_a_phone_is_not_checked_for_id_or_card_numbers():
    assert phone_of("+900101011234") == "+900101011234"


# The email


@pytest.mark.parametrize("sent", [
    "a@b.co",
    "Mei.Ling+form@Example.com.my",
    "900101011234@example.com",   # not checked for id or card numbers
])
def test_an_email_is_kept_as_written(sent):
    assert contact_of(body(phone=None, email=sent)).email == sent


def test_an_email_is_trimmed():
    assert contact_of(body(phone=None, email="  a@b.co ")).email == "a@b.co"


def test_an_email_is_at_most_254_characters():
    domain = "@example.com"
    longest = "a" * (254 - len(domain)) + domain
    assert contact_of(body(phone=None, email=longest)).email == longest
    assert fields_of(body(phone=None, email="a" + longest)) == {"email": TOO_LONG}


@pytest.mark.parametrize("sent", [
    "meiling",
    "meiling.example.com",
    "a@@b.com",
    "a@b@c.com",
    "@b.com",
    "a@",
    "a@bcom",
    "a b@c.com",
    "a@b .com",
    "陈@b.com",
    "a@ｂ.com",
    "a@b.com　x",
])
def test_not_an_email(sent):
    assert fields_of(body(phone=None, email=sent)) == {"email": BAD_EMAIL}


# At least one of the two


@pytest.mark.parametrize(("phone", "email"), [(None, None), ("", ""), ("   ", None), (None, "　")])
def test_neither_a_phone_nor_an_email_is_need_one_under_phone(phone, email):
    assert fields_of(body(phone=phone, email=email)) == {"phone": NEED_ONE}


def test_missing_keys_are_null():
    assert fields_of({}) == {"name": REQUIRED, "phone": NEED_ONE}


def test_either_one_is_enough_and_both_are_kept():
    assert contact_of(body(phone=None, email="a@b.co")).phone is None
    both = contact_of(body(email="a@b.co"))
    assert (both.phone, both.email) == ("+60123456789", "a@b.co")


def test_a_wrong_email_does_not_make_the_phone_need_one():
    assert fields_of(body(phone=None, email="nope")) == {"email": BAD_EMAIL}


# The name


def test_the_name_is_trimmed():
    assert contact_of(body(name="  陈美玲 ")).name == "陈美玲"


def test_the_name_is_one_to_sixty_characters():
    assert contact_of(body(name="陈" * 60)).name == "陈" * 60
    assert contact_of(body(name=EMOJI * 60)).name == EMOJI * 60
    assert fields_of(body(name="陈" * 61)) == {"name": TOO_LONG}
    # trimmed before counting
    assert contact_of(body(name=" " + "a" * 60 + " ")).name == "a" * 60


@pytest.mark.parametrize("name", [None, "", "   ", "　"])
def test_the_name_is_required(name):
    assert fields_of(body(name=name)) == {"name": REQUIRED}


@pytest.mark.parametrize("name", [ID_NUMBER, "Tan 900101011234", CARD_NUMBER, "４１１１１１１１１１１１１１１１"])
def test_a_name_that_looks_like_an_id_or_card_is_sensitive(name):
    assert fields_of(body(name=name)) == {"name": SENSITIVE}


# Text that cannot be kept


@pytest.mark.parametrize("text", [
    "陈\n美玲", "陈\r美玲", "陈\t美玲", "陈\x00美玲", "陈\x1b美玲", "陈\x7f美玲", "陈\x85美玲",
    "陈 美玲", "陈 美玲",
    "陈\ud800美玲", "陈\udfff", "\ud83d",   # lone surrogates
    "陈美玲\n",                             # even at the end, where trimming would take it
])
def test_control_characters_and_lone_surrogates_are_bad_text(text):
    assert fields_of(body(name=text)) == {"name": BAD_TEXT}
    assert fields_of(body(phone=text)) == {"phone": BAD_TEXT}
    assert fields_of(body(phone=None, email=text)) == {"email": BAD_TEXT}
    for cell in ADDRESS_FIELDS:
        assert fields_of(body(address=address(**{cell: text})), ADDRESS_REQUIRED) == {cell: BAD_TEXT}


def test_a_paired_surrogate_is_a_character_like_any():
    assert contact_of(body(name="陈" + EMOJI)).name == "陈" + EMOJI


# Which code a field gets


def test_bad_text_comes_before_too_long():
    assert fields_of(body(name="\n" + "a" * 70)) == {"name": BAD_TEXT}
    assert fields_of(body(phone="\t" + "0" * 50)) == {"phone": BAD_TEXT}


def test_too_long_comes_before_sensitive():
    assert fields_of(body(name=ID_NUMBER + "a" * 60)) == {"name": TOO_LONG}


def test_sensitive_comes_before_the_way_of_writing():
    assert fields_of(body(address=address(line1=ID_NUMBER)), ADDRESS_REQUIRED) == {"line1": SENSITIVE}


def test_too_long_comes_before_the_way_of_writing():
    assert fields_of(body(phone="x" * 41)) == {"phone": TOO_LONG}
    assert fields_of(body(phone=None, email="x" * 255)) == {"email": TOO_LONG}


def test_every_wrong_field_at_once_in_the_window_s_order():
    sent = {
        "address": {"state": "Selangor", "city": "KL " + ID_NUMBER, "postcode": "1" * 11,
                    "line2": "x\ny", "line1": None},
        "email": "a@b@c",
        "phone": "6591234567",
        "name": "",
    }
    fields = fields_of(sent, ADDRESS_REQUIRED)
    assert fields == {
        "name": REQUIRED, "phone": BAD_PHONE, "email": BAD_EMAIL, "line1": REQUIRED,
        "line2": BAD_TEXT, "postcode": TOO_LONG, "city": SENSITIVE, "state": REQUIRED,
    }
    assert list(fields) == list(FIELDS)


def test_the_answer_holds_nothing_that_was_filled_in():
    sent = {"name": "陈美玲 " + ID_NUMBER, "phone": "6591234567", "email": "meiling@b@c",
            "address": address(line1="Jalan Rahsia " + CARD_NUMBER, state="Selangor")}
    checked = check_contact(sent, ADDRESS_REQUIRED)
    shown = repr(checked) + str(checked.fields) + json.dumps(checked.fields)
    for filled in ("陈美玲", "900101", "6591234567", "meiling", "Rahsia", "4111", "Selangor"):
        assert filled not in shown
    assert set(checked.fields.values()) <= {REQUIRED, NEED_ONE, BAD_PHONE, BAD_EMAIL, SENSITIVE, TOO_LONG, BAD_TEXT}


# The address


def test_no_address_drops_whatever_is_sent():
    for sent in (address(), address(line1=ID_NUMBER, state="Nowhere"), "12 Jalan Bukit", [1, 2], 5,
                 {"country": "SG"}, None):
        assert contact_of(body(address=sent), ADDRESS_NONE).address is None


def test_an_optional_address_left_empty_is_none():
    for sent in (None, {}, dict.fromkeys(ADDRESS_FIELDS), dict.fromkeys(ADDRESS_FIELDS, " "),
                 dict.fromkeys(ADDRESS_FIELDS, "")):
        assert contact_of(body(address=sent), ADDRESS_OPTIONAL).address is None


def test_an_optional_address_with_one_cell_filled_is_checked_as_required():
    assert fields_of(body(address={"postcode": "68000"}), ADDRESS_OPTIONAL) == {
        "line1": REQUIRED, "city": REQUIRED, "state": REQUIRED,
    }
    assert fields_of(body(address={"state": "MY-10"}), ADDRESS_OPTIONAL) == {"line1": REQUIRED, "city": REQUIRED}
    # a state not on the list is still a filled cell
    assert fields_of(body(address={"state": "Selangor"}), ADDRESS_OPTIONAL) == {
        "line1": REQUIRED, "city": REQUIRED, "state": REQUIRED,
    }


def test_an_optional_address_filled_in_is_kept():
    kept = contact_of(body(address=address()), ADDRESS_OPTIONAL).address
    assert kept == Address(line1="12, Jalan Bukit 5", line2=None, postcode="68000", city="Ampang", state="MY-10")
    assert kept.country == "MY"


def test_a_required_address_that_is_missing_is_wrong():
    expected = {"line1": REQUIRED, "city": REQUIRED, "state": REQUIRED}
    assert fields_of(body(address=None), ADDRESS_REQUIRED) == expected
    assert fields_of(body(address={}), ADDRESS_REQUIRED) == expected
    assert fields_of(body(address=dict.fromkeys(ADDRESS_FIELDS, " ")), ADDRESS_REQUIRED) == expected
    del_address = body()
    del del_address["address"]
    assert fields_of(del_address, ADDRESS_REQUIRED) == expected


def test_line2_and_postcode_may_be_empty():
    kept = contact_of(body(address=address(line2="  ", postcode=None)), ADDRESS_REQUIRED).address
    assert (kept.line2, kept.postcode) == (None, None)


def test_the_address_is_trimmed():
    kept = contact_of(body(address={"line1": " 12 Jalan ", "line2": " Taman ", "postcode": " 68000 ",
                                    "city": " Ampang ", "state": " MY-10 "}), ADDRESS_REQUIRED).address
    assert (kept.line1, kept.line2, kept.postcode, kept.city, kept.state) == (
        "12 Jalan", "Taman", "68000", "Ampang", "MY-10")


@pytest.mark.parametrize(("cell", "limit"), [("line1", 100), ("line2", 100), ("city", 60), ("postcode", 10)])
def test_address_limits(cell, limit):
    assert getattr(contact_of(body(address=address(**{cell: WIDE_HAN * limit})), ADDRESS_REQUIRED).address,
                   cell) == WIDE_HAN * limit
    assert fields_of(body(address=address(**{cell: "a" * (limit + 1)})), ADDRESS_REQUIRED) == {cell: TOO_LONG}


def test_the_postcode_is_not_checked():
    assert contact_of(body(address=address(postcode="ABC 12")), ADDRESS_REQUIRED).address.postcode == "ABC 12"


@pytest.mark.parametrize("state", STATES)
def test_each_state_is_taken(state):
    assert contact_of(body(address=address(state=state)), ADDRESS_REQUIRED).address.state == state


@pytest.mark.parametrize("state", [None, "", "MY-00", "MY-17", "my-10", "MY10", "Selangor", "MY-1", "SG-01",
                                   "X" * 500])
def test_a_state_not_on_the_list_is_required_however_long(state):
    assert fields_of(body(address=address(state=state)), ADDRESS_REQUIRED) == {"state": REQUIRED}


@pytest.mark.parametrize("cell", ["line1", "line2", "city"])
@pytest.mark.parametrize("text", [ID_NUMBER, "900101011234", CARD_NUMBER, "4111-1111-1111-1111"])
def test_an_address_that_looks_like_an_id_or_card_is_sensitive(cell, text):
    assert fields_of(body(address=address(**{cell: "Unit A " + text})), ADDRESS_REQUIRED) == {cell: SENSITIVE}


def test_a_malaysian_phone_in_an_address_is_not_sensitive():
    # twelve digits with a date after `60`, which is a phone
    assert contact_of(body(address=address(line2="call 601231145678")), ADDRESS_REQUIRED).address


# A body that is not the form's shape


@pytest.mark.parametrize("sent", [None, [], ["陈美玲"], "陈美玲", 5, True])
def test_a_body_that_is_not_an_object(sent):
    with pytest.raises(MalformedContact):
        check_contact(sent, ADDRESS_NONE)


@pytest.mark.parametrize("sent", [
    body(Name="陈美玲"),
    body(country="MY"),
    body(line1="12 Jalan"),
    {**body(), "0123456789": "x"},
])
def test_a_key_the_form_does_not_have(sent):
    with pytest.raises(MalformedContact):
        check_contact(sent, ADDRESS_NONE)


@pytest.mark.parametrize("sent", [
    body(name=5), body(name=["陈"]), body(phone=123456789), body(phone=True), body(email={"a": "b"}),
])
def test_a_field_that_is_not_text_nor_null(sent):
    with pytest.raises(MalformedContact):
        check_contact(sent, ADDRESS_NONE)


@pytest.mark.parametrize("rule", [ADDRESS_OPTIONAL, ADDRESS_REQUIRED])
@pytest.mark.parametrize("sent", [
    "12 Jalan Bukit", ["12 Jalan Bukit"], 5,
    address(country="MY"), address(Line1="x"), address(line1=12), address(state=10), address(postcode=68000),
])
def test_an_address_that_is_not_the_form_s_shape(rule, sent):
    with pytest.raises(MalformedContact):
        check_contact(body(address=sent), rule)


def test_a_malformed_body_is_told_apart_from_a_wrong_one_whatever_else_is_wrong():
    with pytest.raises(MalformedContact):
        check_contact(body(name="", phone=None, extra=1), ADDRESS_NONE)
    checked = check_contact(body(name=""), ADDRESS_NONE)
    assert isinstance(checked, Checked) and checked.fields == {"name": REQUIRED}


def test_a_malformed_body_s_message_holds_nothing_sent():
    for sent in (body(name=900101011234), {**body(), "meiling@example.com": "x"}, ["012-345 6789"]):
        with pytest.raises(MalformedContact) as raised:
            check_contact(sent, ADDRESS_REQUIRED)
        for filled in ("900101011234", "meiling", "012-345", "陈美玲"):
            assert filled not in str(raised.value)


# Kept as text


def full():
    return contact_of(body(email="meiling@example.com", address=address(line2="Taman Bukit 陈 " + EMOJI)),
                      ADDRESS_REQUIRED)


def test_the_text_reads_back_the_same():
    contact = full()
    assert loads(dumps(contact)) == contact
    no_address = contact_of(body(email="a@b.co"))
    assert loads(dumps(no_address)) == no_address
    email_only = contact_of(body(phone=None, email="a@b.co"))
    assert loads(dumps(email_only)) == email_only


def test_chinese_and_emoji_are_not_escaped():
    text = dumps(full())
    assert "陈美玲" in text and EMOJI in text
    assert "\\u" not in text


def test_the_text_is_json_of_the_call_s_fields():
    kept = json.loads(dumps(full()))
    assert kept["name"] == "陈美玲" and kept["phone"] == "+60123456789" and kept["email"] == "meiling@example.com"
    assert kept["address"] == {"line1": "12, Jalan Bukit 5", "line2": "Taman Bukit 陈 " + EMOJI, "postcode": "68000",
                               "city": "Ampang", "state": "MY-10", "country": "MY"}


def test_every_field_at_its_limit_in_four_byte_characters_fits_the_encrypted_column():
    domain = "@example.com"
    sent = {
        "name": EMOJI * 60,
        "phone": "+" + "9" * 15,
        "email": "a" * (254 - len(domain)) + domain,
        "address": {"line1": WIDE_HAN * 100, "line2": EMOJI * 100, "postcode": WIDE_HAN * 10,
                    "city": EMOJI * 60, "state": "MY-10"},
    }
    contact = contact_of(sent, ADDRESS_REQUIRED)
    text = dumps(contact)
    assert len(text.encode("utf-8")) <= vault.MAX_PLAINTEXT_BYTES
    assert loads(text) == contact
    # Why nothing is escaped: escaped, it would not fit.
    escaped = json.dumps(json.loads(text), separators=(",", ":"))
    assert len(escaped.encode("utf-8")) > vault.MAX_PLAINTEXT_BYTES


@pytest.mark.parametrize("text", [
    "", "not json", "{", "null", "[]", "5", '"陈美玲"', "{}",
    '{"name":"陈","phone":"+60123456789","email":null}',
    '{"name":"陈","phone":"+60123456789","email":null,"address":null,"extra":1}',
    '{"name":5,"phone":"+60123456789","email":null,"address":null}',
    '{"name":"","phone":"+60123456789","email":null,"address":null}',
    '{"name":null,"phone":"+60123456789","email":null,"address":null}',
    '{"name":"陈","phone":null,"email":null,"address":null}',
    '{"name":"陈","phone":"","email":null,"address":null}',
    '{"name":"陈","phone":60123456789,"email":null,"address":null}',
    '{"name":"\\ud800","phone":"+60123456789","email":null,"address":null}',
    '{"name":"陈\\n","phone":"+60123456789","email":null,"address":null}',
    '{"name":"陈","phone":"+60123456789","email":null,"address":"12 Jalan"}',
    '{"name":"陈","phone":"+60123456789","email":null,"address":{}}',
    '{"name":"陈","phone":"+60123456789","email":null,"address":{"line1":"a","line2":null,"postcode":null,'
    '"city":"b","state":"MY-10"}}',
    '{"name":"陈","phone":"+60123456789","email":null,"address":{"line1":"a","line2":null,"postcode":null,'
    '"city":"b","state":"MY-17","country":"MY"}}',
    '{"name":"陈","phone":"+60123456789","email":null,"address":{"line1":"a","line2":null,"postcode":null,'
    '"city":"b","state":"MY-10","country":"SG"}}',
    '{"name":"陈","phone":"+60123456789","email":null,"address":{"line1":null,"line2":null,"postcode":null,'
    '"city":"b","state":"MY-10","country":"MY"}}',
    "[" * 100_000 + "]" * 100_000,
    "1" * 10_000,
])
def test_text_that_is_not_kept_details_is_unreadable_and_nothing_else(text):
    with pytest.raises(Unreadable):
        loads(text)


@pytest.mark.parametrize("value", [None, b'{"name":"x"}', 5, {"name": "陈"}])
def test_what_is_not_text_is_unreadable(value):
    with pytest.raises(Unreadable):
        loads(value)


def test_unreadable_says_nothing_of_the_text():
    with pytest.raises(Unreadable) as raised:
        loads('{"name":"陈美玲","phone":"+60123456789","email":"meiling@example.com","address":5}')
    for filled in ("陈美玲", "60123456789", "meiling"):
        assert filled not in str(raised.value)


# Masked for `contact find`


def with_phone(phone):
    return Contact(name="陈美玲", phone=phone, email=None, address=None)


@pytest.mark.parametrize(("phone", "shown"), [
    ("+60123456789", "+60 12 *** 6789"),     # a mobile keeps two after +60
    ("+601112345678", "+60 11 *** 5678"),
    ("+6012345678", "+60 12 *** 5678"),
    ("+60312345678", "+60 3 *** 5678"),      # a landline keeps one
    ("+6031234567", "+60 3 *** 4567"),
    ("+6591234567", "+*** 4567"),            # foreign
    ("+123456789012345", "+*** 2345"),
])
def test_the_phone_is_masked(phone, shown):
    assert masked(with_phone(phone))["phone"] == shown


@pytest.mark.parametrize(("email", "shown"), [
    ("meiling@example.com", "m***@example.com"),
    ("Mei.Ling+form@Example.com.my", "M***@Example.com.my"),
    ("ab@b.co", "a***@b.co"),
    ("a@example.com", "***@example.com"),    # one character before `@` is hidden too
])
def test_the_email_is_masked(email, shown):
    assert masked(Contact(name="陈美玲", phone=None, email=email, address=None))["email"] == shown


def test_the_name_is_shown_and_missing_fields_stay_null():
    assert masked(with_phone("+60123456789")) == {
        "name": "陈美玲", "phone": "+60 12 *** 6789", "email": None, "address": None,
    }


def test_of_the_address_only_the_postcode_city_and_state():
    shown = masked(full())
    assert shown["address"] == {"postcode": "68000", "city": "Ampang", "state": "MY-10"}
    assert "Jalan" not in json.dumps(shown, ensure_ascii=False)
    assert "Taman" not in json.dumps(shown, ensure_ascii=False)
    no_postcode = contact_of(body(address=address(postcode=None)), ADDRESS_REQUIRED)
    assert masked(no_postcode)["address"] == {"postcode": None, "city": "Ampang", "state": "MY-10"}


def test_the_masked_phone_and_email_hide_the_middle():
    shown = masked(full())
    assert "345" not in shown["phone"]
    assert "meiling" not in shown["email"]


# Nothing in a repr


def test_repr_holds_no_contact():
    contact = full()
    for shown in (repr(contact), str(contact), repr(contact.address), str(contact.address),
                  repr(Checked(contact=contact)), f"{contact!r} {contact}"):
        for filled in ("陈美玲", "60123456789", "6789", "meiling", "Jalan", "Ampang", "68000", "MY-10"):
            assert filled not in shown


# The `ref` of an answer


@pytest.mark.parametrize("ref", [
    "SR-2027-0001", "a", "A" * 100, "crm:lead.42_x", "0",
    "60123456789",                   # the customer's phone is taken all the same
    "SR-0123456789",
    "lead.meiling.example.com",      # and so is their email, as far as 12.4 lets it be written
])
def test_a_ref_written_as_12_4_says_is_taken(ref):
    assert answer_ref({"ref": ref, "display": "一个工作日内联系您"}) == ref


@pytest.mark.parametrize("ref", [
    "", "A" * 101, "SR 1", "SR/1", "SR#1", "编号1", "meiling@example.com", "SR-1\n", " SR-1", "ＳＲ1",
    5, 1.5, True, None, ["SR-1"], {"id": "SR-1"},
])
def test_a_ref_not_written_as_12_4_says_is_none(ref):
    assert answer_ref({"ref": ref}) is None


@pytest.mark.parametrize("data", [None, {}, {"display": "ok"}, "SR-1", ["SR-1"], 5])
def test_an_answer_without_a_ref_has_none(data):
    assert answer_ref(data) is None
