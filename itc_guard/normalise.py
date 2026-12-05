"""Cell normalisation and parsing (AGENTS.md input card; decisions 2-3; choices E1-E4, E12).

Every function here is pure and takes the raw cell text exactly as read from the CSV.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")
ONE_RUPEE = Decimal("1.00")
ZERO = Decimal("0.00")

_NOT_ALNUM = re.compile(r"[^A-Z0-9]")
_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")  # plain decimal only: no exponent, NaN, Infinity
_YEAR_FIRST = re.compile(r"^(\d{4})([-/.])(\d{1,2})\2(\d{1,2})$")
_DAY_FIRST = re.compile(r"^(\d{1,2})([-/.])(\d{1,2})\2(\d{4})$")


def norm_gstin(raw: str) -> str:
    """GSTIN: uppercased and trimmed."""
    return raw.strip().upper()


def norm_invoice(raw: str) -> str:
    """invoice_no: uppercased, then everything except A-Z and 0-9 removed ('INV/24-001' -> 'INV24001')."""
    return _NOT_ALNUM.sub("", raw.upper())


def money(x: Decimal) -> Decimal:
    """Round half-up to 2 dp (decision 2). Never floats."""
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def within_one_rupee(a: Decimal, b: Decimal) -> bool:
    """'Within Rs 1' is inclusive: a difference of exactly 1.00 still matches (E12)."""
    return abs(a - b) <= ONE_RUPEE


class CellError(ValueError):
    """A cell that cannot be used; the message is a short reason without the cell text (E2)."""


def parse_amount(raw: str) -> Decimal | None:
    """None for a blank cell; otherwise a non-negative Decimal rounded to 2 dp.

    The rupee sign and commas are stripped first (input card). Raises CellError for text that is not a
    plain decimal number (NaN, Infinity and exponents included) or for a negative amount (E2, E3).
    """
    text = raw.replace("₹", "").replace(",", "").strip()
    if not text:
        return None
    if not _NUMBER.match(text):
        raise CellError("is not a number")
    value = money(Decimal(text))
    if value < 0:
        raise CellError("is negative")
    return value


def parse_date(raw: str) -> date | None:
    """None for a blank cell. Year-first or day-first, separator '-', '/' or '.', never month-first (E4)."""
    text = raw.strip()
    if not text:
        return None
    m = _YEAR_FIRST.match(text)
    if m:
        year, month, day = int(m.group(1)), int(m.group(3)), int(m.group(4))
    else:
        m = _DAY_FIRST.match(text)
        if not m:
            raise CellError("is not a date in YYYY-MM-DD or DD-MM-YYYY form")
        day, month, year = int(m.group(1)), int(m.group(3)), int(m.group(4))
    try:
        return date(year, month, day)
    except ValueError:
        raise CellError("is not a real calendar date") from None
