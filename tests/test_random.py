"""Randomised: 50 seeds, every fault, random sizes and counts. Engine must agree with the generator."""

import random

import pytest
from helpers import compare_reports, load_gen_case, write_pair

from itc_guard.engine import run

SEEDS = range(1000, 1050)


def random_spec(seed: int) -> tuple[int, dict[str, int]]:
    gen = load_gen_case()
    rng = random.Random(seed)
    faults = {name: rng.randint(1, 4) for name in gen.FAULTS}
    faults["value"] = rng.randint(3, 6)  # the first two value faults (0.50, 1.00) are within tolerance
    faults["formats"] = rng.randint(5, 40)
    return rng.randint(80, 480), faults


@pytest.mark.parametrize("seed", SEEDS)
def test_random_case(tmp_path, seed):
    rows, faults = random_spec(seed)
    register_csv, gstr2b_csv, expected = load_gen_case().build_case(rows, seed, faults)
    reg, g2b = write_pair(tmp_path, register_csv, gstr2b_csv)
    actual = run(reg, g2b).to_dict()
    assert compare_reports(expected, actual) == []
    assert all(n > 0 for n in actual["category_counts"].values()), "every category should appear"
