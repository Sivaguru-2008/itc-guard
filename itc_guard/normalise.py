"""Cell normalisation, parsing and CSV-escaping (AGENTS.md decisions 2-3, 15, 19-20; choices E1-E4, E12).

Every function here is pure and takes the raw cell text exactly as read from the CSV.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext

CENT = Decimal("0.01")
ONE_RUPEE = Decimal("1.00")
ZERO = Decimal("0.00")

_NOT_ALNUM = re.compile(r"[^A-Z0-9]")
_NUMBER = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")  # plain decimal only: no exponent, NaN, Infinity
_COMMA_GROUPED = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+(?:\.\d*)?|\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d*)?)$")
_CURRENCY_PREFIX = re.compile(r"^(?:₹|rs\.?|inr)\s*", re.IGNORECASE)
_YEAR_FIRST = re.compile(r"^(\d{4})([-/.])(\d{1,2})\2(\d{1,2})$")
_DAY_FIRST = re.compile(r"^(\d{1,2})([-/.])(\d{1,2})\2(\d{4})$")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


@contextmanager
def aggregate_precision():
    """A 28-digit input times four heads and 500 rows needs at most 32 digits."""
    with localcontext(prec=40):
        yield


def norm_gstin(raw: str) -> str:
    """GSTIN: uppercased and trimmed."""
    return raw.strip().upper()


def norm_invoice(raw: str) -> str:
    """invoice_no: uppercased, then everything except A-Z and 0-9 removed ('INV/24-001' -> 'INV24001')."""
    return _NOT_ALNUM.sub("", raw.upper())


def money(x: Decimal) -> Decimal:
    """Round half-up to 2 dp (decision 2). Never floats."""
    return x.quantize(CENT, rounding=ROUND_HALF_UP)


def format_inr(value: Decimal) -> str:
    """Format a Decimal in Indian rupee grouping with 2 decimal places (never floats)."""
    q = money(value)
    whole, frac = f"{q:.2f}".split(".")
    sign = "-" if whole.startswith("-") else ""
    whole = whole.lstrip("-")
    head, tail = whole[:-3], whole[-3:]
    groups: list[str] = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    grouped = ",".join([*groups, tail]) if groups else tail
    return f"₹{sign}{grouped}.{frac}"


_INERT_DROP = re.compile(r"[^0-9A-Za-z .,&'()/₹-]")


def inert_text(raw: object, limit: int = 40) -> str:
    """Untrusted CSV text made inert for a server-written sentence: letters, digits, spaces and . , & ' ( ) / ₹ -
    only (no markup, quotes, brackets, pipes, backticks, control characters or newlines), whitespace collapsed,
    at most `limit` characters (cut with an ellipsis)."""
    s = " ".join(_INERT_DROP.sub(" ", str(raw)).split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def within_one_rupee(a: Decimal, b: Decimal) -> bool:
    """'Within Rs 1' is inclusive: a difference of exactly 1.00 still matches (E12)."""
    return abs(a - b) <= ONE_RUPEE


def csv_escape_cell(value: object) -> str:
    """Escape formula-injection prefixes (= + - @) when writing CSV cells (decision 19)."""
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


class CellError(ValueError):
    """A cell that cannot be used; the message is a short reason without the cell text (E2)."""


def parse_amount_with_note(raw: str) -> tuple[Decimal | None, bool]:
    """Return (amount, currency_repaired).

    Strips commas and currency prefixes Rs, Rs., INR, ₹, and a '?' immediately before a digit
    (cp1252 Excel mangling ₹ -> currency_repaired=True) (decision 20).
    Raises CellError for non-numeric text or negative amounts (decisions 15, E2, E3).
    """
    text = raw.strip()
    if not text:
        return None, False

    repaired = False
    if text.startswith("?") and len(text) > 1 and text[1].isdigit():
        text = text[1:]
        repaired = True

    # Handle optional sign before a currency prefix (e.g. "-₹100", "-Rs. 50")
    sign = ""
    if text and text[0] in "+-":
        sign = text[0]
        rest = text[1:].lstrip()
        stripped = _CURRENCY_PREFIX.sub("", rest)
        if stripped != rest:
            text = sign + stripped
        else:
            text = sign + rest
    else:
        text = _CURRENCY_PREFIX.sub("", text)

    text = text.strip()
    if "," in text:
        no_commas = text.replace(",", "").strip()
        if not _COMMA_GROUPED.match(text):
            raise CellError("is not a number")
        text = no_commas
    if not _NUMBER.match(text):
        raise CellError("is not a number")
    try:
        exact = Decimal(text)
        if exact < 0:
            raise CellError("is negative (credit/debit notes out of scope)")
        with localcontext(prec=28):
            value = money(exact)
    except InvalidOperation as exc:
        raise CellError("exceeds supported numeric precision") from exc
    if value < 0:
        raise CellError("is negative (credit/debit notes out of scope)")
    return value, repaired


def parse_amount(raw: str) -> Decimal | None:
    """None for a blank cell; otherwise a non-negative Decimal rounded to 2 dp."""
    value, _ = parse_amount_with_note(raw)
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
