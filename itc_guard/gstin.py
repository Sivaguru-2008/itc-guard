"""GSTIN format and mod-36 check digit (AGENTS.md decision 3). The only checksum implementation."""

from __future__ import annotations

import random
import re

CODE_POINTS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_DIGITS = "0123456789"


def check_char(first14: str) -> str:
    """Check character for the first 14 characters of a GSTIN.

    Luhn mod 36: weights 1, 2, 1, 2 ... from the left; each product is folded to
    (product // 36 + product % 36); the check value makes the weighted sum a multiple of 36.
    """
    total = 0
    for i, ch in enumerate(first14):
        product = CODE_POINTS.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return CODE_POINTS[(36 - total % 36) % 36]


def gstin_problem(gstin: str) -> str | None:
    """None if `gstin` (already normalised) is valid, else a short reason for the report."""
    if not gstin:
        return "gstin is empty"
    if not GSTIN_RE.match(gstin):
        return "gstin format invalid"
    if check_char(gstin[:14]) != gstin[14]:
        return "gstin check digit invalid"
    return None


def is_valid_gstin(gstin: str) -> bool:
    return gstin_problem(gstin) is None


def make_gstin(rng: random.Random, state_code: str = "27") -> str:
    """A valid synthetic GSTIN.

    The PAN's entity-type letter (GSTIN position 6) is always 'X', which real PANs do not use,
    so a generated GSTIN cannot belong to a real taxpayer.
    """
    if len(state_code) != 2 or not state_code.isdigit():
        raise ValueError("state_code must be two digits")
    pan_letters = [rng.choice(_LETTERS) for _ in range(5)]
    pan_letters[3] = "X"
    body = (
        state_code
        + "".join(pan_letters)
        + "".join(rng.choice(_DIGITS) for _ in range(4))
        + rng.choice(_LETTERS)
        + rng.choice("123456789")
        + "Z"
    )
    return body + check_char(body)
