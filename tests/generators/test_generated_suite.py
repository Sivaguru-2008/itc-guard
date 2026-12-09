"""Phase 3: Generate fresh synthetic datasets (deterministic + random seeds) and verify against oracle."""

from __future__ import annotations

import json
import random
from decimal import Decimal
from pathlib import Path

import pytest

from generators.synthetic_gen import SynthSpec, generate_dataset
from itc_guard.engine import run as prod_run

REPO = Path(__file__).resolve().parent.parent.parent
GEN_INPUTS = REPO / "tests" / "generated"
GEN_EXPECTED = REPO / "tests" / "generated_expected"

DETERMINISTIC_SPECS = [
    SynthSpec("g01_1row_clean", 1, 3001, "clean", "minimal", 0),
    SynthSpec("g02_5rows_all_mismatch", 5, 3002, "all_mismatch", "all", 1),
    SynthSpec("g03_25rows_mostly_match", 25, 3003, "mostly_match", "crlf", 2),
    SynthSpec("g04_100rows_mostly_missing", 100, 3004, "mostly_missing", "portal", 3),
    SynthSpec("g05_150rows_high_dup", 150, 3005, "high_dup", "minimal", 4),
    SynthSpec("g06_250rows_mixed", 250, 3006, "mixed", "portal", 0),
    SynthSpec("g07_500rows_mixed", 500, 3007, "mixed", "crlf", 2),
    SynthSpec("g08_500rows_max_bytes", 500, 3008, "max_size", "all", 1),
    SynthSpec("g09_40rows_unusual_inv", 40, 3009, "unusual_inv", "all", 3),
    SynthSpec("g10_50rows_100pct_clean", 50, 3010, "clean", "portal", 4),
]


def _verify_against_expected(case_dir: Path, expected_path: Path) -> None:
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    actual = prod_run(case_dir / "purchase_register.csv", case_dir / "gstr2b.csv").to_dict()

    assert actual["status"] == expected["status"]
    assert actual["row_counts"] == expected["row_counts"]
    assert actual["category_counts"] == expected["category_counts"]
    for tname, et in expected["totals"].items():
        at = actual["totals"][tname]
        assert Decimal(at["amount"]) == Decimal(et["amount"]), (
            f"{case_dir.name}.{tname}: {at['amount']} != {et['amount']}"
        )
        assert set(at["item_ids"]) == set(et["item_ids"])

    e_items = {it["id"]: it for it in expected["items"]}
    a_items = {it["id"]: it for it in actual["items"]}
    assert set(a_items) == set(e_items)
    for iid, ei in e_items.items():
        ai = a_items[iid]
        for f in (
            "category",
            "books_ref",
            "gstr2b_ref",
            "gstin",
            "invoice_no",
            "invoice_no_raw",
            "action",
            "books_tax",
            "gstr2b_tax",
            "itc_supported_by_2b",
            "at_risk",
        ):
            assert ai[f] == ei[f], f"{case_dir.name}.{iid}.{f}: {ai[f]!r} != {ei[f]!r}"


def build_all_phase3_datasets() -> list[dict]:
    meta = []
    for spec in DETERMINISTIC_SPECS:
        meta.append(generate_dataset(spec, GEN_INPUTS, GEN_EXPECTED))
    return meta


@pytest.mark.parametrize("spec", DETERMINISTIC_SPECS, ids=[s.name for s in DETERMINISTIC_SPECS])
def test_deterministic_generated_dataset(spec: SynthSpec):
    info = generate_dataset(spec, GEN_INPUTS, GEN_EXPECTED)
    assert info["bytes_reg"] <= 2 * 1024 * 1024
    assert info["bytes_2b"] <= 2 * 1024 * 1024
    if spec.profile == "max_size":
        assert info["bytes_reg"] > 1_500_000, f"Expected near-2MB file, got {info['bytes_reg']}"
    _verify_against_expected(GEN_INPUTS / spec.name, GEN_EXPECTED / f"{spec.name}.json")


def test_random_seed_unseen_evaluation(tmp_path: Path):
    """Run a fresh truly random-seed evaluation every execution (not cached)."""
    sys_rng = random.SystemRandom()
    profiles = ("clean", "all_mismatch", "mostly_match", "mostly_missing", "high_dup", "mixed", "unusual_inv")
    quotings = ("minimal", "all", "crlf", "portal")
    for i in range(5):
        seed = sys_rng.randint(100_000, 999_999)
        rows = sys_rng.choice((5, 25, 80, 150, 250))
        spec = SynthSpec(
            name=f"rand_{i}_{seed}",
            rows=rows,
            seed=seed,
            profile=profiles[i % len(profiles)],
            quoting=quotings[i % len(quotings)],
            period_idx=i,
        )
        generate_dataset(spec, tmp_path / "inputs", tmp_path / "expected")
        _verify_against_expected(tmp_path / "inputs" / spec.name, tmp_path / "expected" / f"{spec.name}.json")
