"""Identity card and bank card numbers in a text (CHAT-TASK-228).

DESIGN_CONTACT_FORM.md 4 and 12.2. Numbers meant to pass the Luhn check are
built with `with_check`, and the test says so, so a case never passes only
because a digit was mistyped.
"""
import pytest

from app.integrations.sensitive import has_dashed_id, has_id_or_card


def luhn(digits):
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def with_check(body):
    """`body` and the one last digit that makes it pass the Luhn check."""
    return next(body + str(digit) for digit in range(10) if luhn(body + str(digit)))


def wrong_check(body):
    """`body` and a last digit one away from the right one."""
    right = with_check(body)
    return body + str((int(right[-1]) + 1) % 10)


# Identity card numbers


@pytest.mark.parametrize("text", [
    "900101-01-1234",
    "IC: 900101-01-1234, thanks",
    "901399-99-1234",   # the date is not looked at with the dashes
    "601231-14-5678",   # nor `60` in front
])
def test_dashed_id_is_found_by_both(text):
    assert has_id_or_card(text)
    assert has_dashed_id(text)


@pytest.mark.parametrize("text", [
    "900101011234",
    "我的 IC 是 851231145678",
    "000229011234",     # 29 February, any year
    "ic900101011234",
])
def test_twelve_digits_with_a_date_are_an_id(text):
    assert has_id_or_card(text)
    assert not has_dashed_id(text)


@pytest.mark.parametrize("text", [
    "900230011234",     # 30 February
    "900431011234",     # 31 April
    "901301011234",     # month 13
    "900001011234",     # month 0
    "900100011234",     # day 0
    "900132011234",     # 32 January
    "601231011234",     # `60` in front is a phone
    "900101 011234",    # twelve, but not all together
])
def test_twelve_digits_without_a_date_are_not_an_id(text):
    assert not has_id_or_card(text)


def test_an_order_number_that_starts_with_a_date_is_stopped():
    # Accepted by design (12.2): the customer has to write it another way.
    assert has_id_or_card("订单 261231000123")


# Card numbers


@pytest.mark.parametrize("number", [
    "4111111111111111",
    "4222222222222",    # 13
    "378282246310005",  # 15, `37`
    "340000000000009",  # 15, `34`
    with_check("411111111111111111"),  # 19
    with_check("5500000000000"),       # 14
])
def test_card_that_passes_the_check_is_found(number):
    assert luhn(number)
    assert has_id_or_card(number)
    assert has_id_or_card(f"card {number} please")
    assert not has_dashed_id(number)


@pytest.mark.parametrize("number", [
    "4111111111111112",
    wrong_check("422222222222"),
    wrong_check("37828224631000"),
    wrong_check("411111111111111111"),
])
def test_card_one_digit_off_is_not_found(number):
    assert not luhn(number)
    assert not has_id_or_card(number)


@pytest.mark.parametrize("text", [
    "4111 1111 1111 1111",
    "4111-1111-1111-1111",
    "4111 1111-1111 1111",
    "3782 822463 10005",
    "4 1 1 1 1 1 1 1 1 1 1 1 1 1 1 1",
])
def test_one_space_or_dash_between_digits_keeps_one_run(text):
    assert has_id_or_card(text)


@pytest.mark.parametrize("text", [
    "4111  1111 1111 1111",
    "4111 -1111-1111-1111",
    "4111--1111-1111-1111",
    "4111 1111 1111\n1111",
    "4111.1111.1111.1111",
])
def test_two_signs_or_another_sign_break_the_run(text):
    assert not has_id_or_card(text)


@pytest.mark.parametrize("number", [
    "6011111111111117",
    with_check("601234567890"),
    with_check("60123456789012345"),
])
def test_card_that_starts_with_60_is_not_found(number):
    assert luhn(number)
    assert not has_id_or_card(number)


@pytest.mark.parametrize("body", ["41111111111111", "35693803564380", "55000000000000", "30000000000000"])
def test_fifteen_digits_only_after_34_or_37(body):
    number = with_check(body)
    assert luhn(number)
    assert not has_id_or_card(number)


# Full width and neighbours


def test_full_width_digits_count_as_ascii():
    assert has_id_or_card("９００１０１-０１-１２３４")
    assert has_dashed_id("９００１０１-０１-１２３４")
    assert has_id_or_card("９００１０１０１１２３４")
    assert has_id_or_card("４１１１ １１１１ １１１１ １１１１")
    assert has_id_or_card("4111１１１１11111111")
    assert not has_id_or_card("９００２３００１１２３４")
    assert not has_id_or_card("４１１１１１１１１１１１１１１２")


@pytest.mark.parametrize("text", [
    "1900101-01-1234",
    "900101-01-12345",
    "900101-01-1234-5",
    "7900101-01-123412345678",
    "１900101-01-1234",
])
def test_dashed_id_with_more_digits_around_is_not_one(text):
    assert not has_dashed_id(text)


@pytest.mark.parametrize("text", [
    "12345678900101011234",      # 20 digits: neither 12 nor a card
    "90010101123412345678",
    "41111111111111111111",
    "4111111111111111 1111",
    "１41111111111111111111",
])
def test_numbers_with_more_digits_around_are_not_found(text):
    assert not has_id_or_card(text)


# What must not be stopped


@pytest.mark.parametrize("phone", [
    "0123456789", "012-345 6789", "012-3456789", "012 345 6789", "(012) 345-6789",
    "+60123456789", "+60 12-345 6789", "+6012 345 6789", "60123456789",
    "01112345678", "011-1234 5678", "+60 11-1234 5678", "601112345678", "+601112345678",
    "03-2161 2345", "(03) 2161 2345", "+603-2161 2345", "+60 3 2161 2345", "603 2161 2345",
    "082-123 456", "+6082 123456", "012.345.6789", "０１２-３４５ ６７８９", "＋６０１２３４５６７８９",
    "请打 012-345 6789 或 03-2161 2345",
])
def test_malaysian_phones_are_not_stopped(phone):
    assert not has_id_or_card(phone)
    assert not has_dashed_id(phone)


@pytest.mark.parametrize("serial", [
    "490154203237518",
    "IMEI 490154203237518",
    "49-015420-323751-8",
    with_check("35693803564380"),
    with_check("86000000000000"),
    "R58M12ABCDE",
    "F2LXK0ABJC67",
    "SN: C02XK1ABJG5H",
])
def test_handset_numbers_are_not_stopped(serial):
    assert not has_id_or_card(serial)
    assert not has_dashed_id(serial)


@pytest.mark.parametrize("order", [
    "SO-2026-000123",
    "INV20261231A0042",
    "ORD-AB12-3456-7890",
    "A1B2C3D4E5F6G7H8",
    "MY2612310001X",
    "PO#2026/12/31-0007",
])
def test_order_numbers_with_letters_are_not_stopped(order):
    assert not has_id_or_card(order)
    assert not has_dashed_id(order)


# Any text gets an answer


def test_empty_text():
    assert not has_id_or_card("")
    assert not has_dashed_id("")


@pytest.mark.parametrize("text", [
    "订" * 200_000,
    "1-" * 200_000,
    "1 " * 200_000,
    "9" * 200_000,
    "12 " * 100_000,
    "\ud800" * 1_000,
])
def test_long_text_is_answered(text):
    assert not has_id_or_card(text)
    assert not has_dashed_id(text)


def test_long_text_with_a_number_at_the_end():
    assert has_id_or_card("订" * 200_000 + " 4111 1111 1111 1111")
    assert has_dashed_id("a " * 200_000 + "900101-01-1234")
