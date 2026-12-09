from datetime import date
from decimal import Decimal

import pytest

from itc_guard.normalise import (
    CellError,
    csv_escape_cell,
    norm_gstin,
    norm_invoice,
    parse_amount,
    parse_amount_with_note,
    parse_date,
    within_one_rupee,
)


def test_gstin_is_trimmed_and_uppercased():
    assert norm_gstin("  27dkqxu1399r7z2 ") == "27DKQXU1399R7Z2"


@pytest.mark.parametrize(
    ("raw", "norm"),
    [
        ("INV/24-001", "INV24001"),  # the AGENTS.md example pair
        ("inv 24001", "INV24001"),
        (" ab_12.3 ", "AB123"),
        ("#tx/0142-a", "TX0142A"),
        ("//--", ""),
        ("", ""),
    ],
)
def test_invoice_keeps_only_letters_and_digits(raw, norm):
    assert norm_invoice(raw) == norm


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("1000", Decimal("1000.00")),
        ("1,23,456.50", Decimal("123456.50")),  # Indian grouping
        ("₹1,23,456.50", Decimal("123456.50")),
        ("₹ 900", Decimal("900.00")),
        ("Rs. 1,23,456.50", Decimal("123456.50")),
        ("Rs 900", Decimal("900.00")),
        ("INR 1200.50", Decimal("1200.50")),
        ("inr 50", Decimal("50.00")),
        ("?1,23,456.50", Decimal("123456.50")),
        ("123,456.50", Decimal("123456.50")),
        (" 12.345 ", Decimal("12.35")),  # half-up on read (E3)
        ("0.005", Decimal("0.01")),
        ("0.004", Decimal("0.00")),
        ("2.675", Decimal("2.68")),  # a float would give 2.67
        (".5", Decimal("0.50")),
        ("+7", Decimal("7.00")),
        ("0", Decimal("0.00")),
    ],
)
def test_parse_amount(raw, value):
    assert parse_amount(raw) == value
    assert parse_amount(raw).as_tuple().exponent == -2


@pytest.mark.parametrize("raw", ["", "   "])
def test_blank_amount_is_none(raw):
    assert parse_amount(raw) is None


@pytest.mark.parametrize(
    "raw",
    ["12O0", "abc", "NaN", "nan", "Infinity", "-inf", "1e3", "1_000", "(100)", "1.2.3", ",", "Rs", "₹", "1₹2"],
)
def test_not_a_number(raw):
    with pytest.raises(CellError, match="is not a number"):
        parse_amount(raw)


def test_negative_amount_is_rejected():
    with pytest.raises(CellError, match="credit/debit notes out of scope"):
        parse_amount("-5.00")
    with pytest.raises(CellError, match="credit/debit notes out of scope"):
        parse_amount("-₹100.00")


def test_question_mark_before_digit_flags_currency_repaired():
    val, repaired = parse_amount_with_note("?1,234.50")
    assert val == Decimal("1234.50") and repaired is True
    val2, repaired2 = parse_amount_with_note("₹1,234.50")
    assert val2 == Decimal("1234.50") and repaired2 is False
    with pytest.raises(CellError, match="is not a number"):
        parse_amount_with_note("?abc")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("=SUM(A1:A2)", "'=SUM(A1:A2)"),
        ("+cmd|' /C calc'!A0", "'+cmd|' /C calc'!A0"),
        ("-1+1", "'-1+1"),
        ("@SUM(1,2)", "'@SUM(1,2)"),
        ("Normal text", "Normal text"),
        ("123.45", "123.45"),
        ("", ""),
        (None, ""),
    ],
)
def test_csv_escape_cell(raw, expected):
    assert csv_escape_cell(raw) == expected


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("2026-11-05", date(2026, 11, 5)),
        ("05-11-2026", date(2026, 11, 5)),
        ("05/11/2026", date(2026, 11, 5)),
        ("05.11.2026", date(2026, 11, 5)),
        ("2026/11/05", date(2026, 11, 5)),
        ("5-11-2026", date(2026, 11, 5)),
        (" 2026-11-05 ", date(2026, 11, 5)),
    ],
)
def test_parse_date(raw, value):
    assert parse_date(raw) == value


@pytest.mark.parametrize(
    "raw",
    [
        "31-02-2026",  # impossible
        "11/25/2026",  # month-first is never read (E4): month 25
        "05-11-26",  # two-digit year
        "2026-11-05 00:00:00",
        "05-11/2026",  # mixed separators
        "Nov 5 2026",
    ],
)
def test_bad_dates(raw):
    with pytest.raises(CellError):
        parse_date(raw)


def test_blank_date_is_none():
    assert parse_date("  ") is None


def test_within_one_rupee_is_inclusive():
    assert within_one_rupee(Decimal("100.00"), Decimal("101.00"))
    assert within_one_rupee(Decimal("101.00"), Decimal("100.00"))
    assert not within_one_rupee(Decimal("100.00"), Decimal("101.01"))
