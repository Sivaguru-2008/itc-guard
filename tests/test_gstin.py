import random

import pytest

from itc_guard.gstin import CODE_POINTS, check_char, gstin_problem, is_valid_gstin, make_gstin

# Ten synthetic GSTINs (PAN entity letter 'X', so none can be real). Check digits were computed
# with _reference_check_char below, not with itc_guard.gstin.
VALID = [
    "27DKQXU1399R7Z2",
    "29ZSRXY7973A2ZN",
    "27DJDXA7536I6ZL",
    "07ABCXE1234F1ZX",
    "33PQRXT5678K2ZY",
    "24LMNXP0001Q9ZZ",
    "19QWEXR4455T3ZI",
    "09ZZZXZ9999Z9Z2",
    "36AAAXA0000A1ZS",
    "06HJKXL2468M5ZZ",
]


def _reference_check_char(first14: str) -> str:
    """Independent formulation (right to left, factor starting at 2), as in GSTN's published JS."""
    factor, total = 2, 0
    for ch in reversed(first14):
        product = factor * CODE_POINTS.index(ch)
        factor = 1 if factor == 2 else 2
        total += product // 36 + product % 36
    return CODE_POINTS[(36 - total % 36) % 36]


@pytest.mark.parametrize("gstin", VALID)
def test_valid_synthetic_gstins(gstin):
    assert _reference_check_char(gstin[:14]) == gstin[14]
    assert check_char(gstin[:14]) == gstin[14]
    assert is_valid_gstin(gstin)


@pytest.mark.parametrize("gstin", VALID)
def test_any_wrong_check_digit_is_rejected(gstin):
    for ch in CODE_POINTS:
        if ch != gstin[14]:
            assert gstin_problem(gstin[:14] + ch) == "gstin check digit invalid"


@pytest.mark.parametrize("gstin", VALID)
def test_single_character_substitution_is_rejected(gstin):
    # Luhn mod 36 catches every single-character change that keeps the format valid.
    for pos in range(14):
        for ch in CODE_POINTS:
            if ch == gstin[pos]:
                continue
            corrupted = gstin[:pos] + ch + gstin[pos + 1 :]
            assert not is_valid_gstin(corrupted), corrupted


def test_adjacent_digit_transposition_is_rejected():
    gstin = "27DKQXU1399R7Z2"
    swapped = gstin[:7] + gstin[8] + gstin[7] + gstin[9:]  # 1399 -> 3199
    assert gstin_problem(swapped) == "gstin check digit invalid"


@pytest.mark.parametrize(
    ("gstin", "reason"),
    [
        ("", "gstin is empty"),
        ("27DKQXU1399R7Z", "gstin format invalid"),  # 14 chars
        ("27DKQXU1399R7Z22", "gstin format invalid"),  # 16 chars
        ("2ADKQXU1399R7Z2", "gstin format invalid"),  # state code not digits
        ("27DKQXU1399R0Z2", "gstin format invalid"),  # entity number 0
        ("27DKQXU1399R7Y2", "gstin format invalid"),  # 14th char must be Z
        ("27dkqxu1399r7z2", "gstin format invalid"),  # validator expects normalised input
    ],
)
def test_format_errors(gstin, reason):
    assert gstin_problem(gstin) == reason


def test_make_gstin_is_valid_synthetic_and_deterministic():
    rng_a, rng_b = random.Random(7), random.Random(7)
    made = [make_gstin(rng_a, "29") for _ in range(200)]
    assert made == [make_gstin(rng_b, "29") for _ in range(200)]
    for g in made:
        assert is_valid_gstin(g) and g.startswith("29") and g[5] == "X"
        assert _reference_check_char(g[:14]) == g[14]


def test_cross_check_gen_case_and_engine_on_1000_gstins_plus_corruptions():
    """Decision 18: cross-check gen_case.py's independent check digit vs itc_guard.gstin on 1,000 GSTINs."""
    from helpers import load_gen_case

    gen = load_gen_case()
    rng = random.Random(2026)
    states = ("27", "29", "24", "33", "07", "09", "19", "36")
    for i in range(1000):
        state = states[i % len(states)]
        g = gen.make_gstin(rng, state)
        assert is_valid_gstin(g), g
        assert check_char(g[:14]) == gen.gstin_check_char(g[:14]) == g[14]
        # Single-character corruption at a deterministic position
        pos = i % 15
        bad_ch = next(c for c in CODE_POINTS if c != g[pos])
        corrupted = g[:pos] + bad_ch + g[pos + 1 :]
        assert not is_valid_gstin(corrupted), corrupted
        if pos < 14:
            assert gen.gstin_check_char(corrupted[:14]) != corrupted[14]
        else:
            assert gen.gstin_check_char(corrupted[:14]) != bad_ch
