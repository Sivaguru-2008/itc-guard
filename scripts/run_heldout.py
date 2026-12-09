"""Generate N fresh held-out cases (seeds >= 90000) into outputs/heldout/ and run them.

Held-out cases stand in for unseen judge inputs and are NEVER committed (outputs/ is gitignored).
Do not tune agent instructions against held-out cases; they only measure generalisation.

Usage:
  python scripts/run_heldout.py --count 5 [--live] [--model ...] [--base-seed 90001]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HELDOUT_DIR = REPO / "outputs" / "heldout"


def _load_gen_case():
    spec = importlib.util.spec_from_file_location("gen_case", REPO / "scripts" / "gen_case.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gen_case"] = mod
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate and run held-out ITC Guard cases (seeds >= 90000).")
    parser.add_argument("--count", type=int, default=5, help="number of held-out cases to generate")
    parser.add_argument("--base-seed", type=int, default=90001, help="starting seed (must be >= 90000)")
    parser.add_argument("--live", action="store_true", help="run against live TrueForge agent")
    parser.add_argument("--model", default=None, help="override ITC_MODEL for live runs")
    parser.add_argument(
        "--budget-usd",
        type=float,
        default=None,
        help="live: USD cap passed to run_suite.py (required with --live; see docs/PRICES.md)",
    )
    args = parser.parse_args(argv)

    if args.live and (args.budget_usd is None or args.budget_usd <= 0):
        print("ERROR: --budget-usd is required for --live held-out runs (Phase 5 budget rule)", file=sys.stderr)
        return 2

    if args.base_seed < 90000:
        print("ERROR: held-out seeds must be >= 90000", file=sys.stderr)
        return 2

    gen = _load_gen_case()
    if HELDOUT_DIR.exists():
        shutil.rmtree(HELDOUT_DIR)
    HELDOUT_DIR.mkdir(parents=True, exist_ok=True)

    for i in range(args.count):
        seed = args.base_seed + i
        rng = random.Random(seed)
        rows = rng.randint(80, 260)
        portal = i % 3 == 1
        cp1252 = i % 3 == 2
        faults: dict[str, int] = {
            "dup": rng.randint(1, 3),
            "norm_collision": rng.randint(1, 2),
            "taxhead": rng.randint(1, 3),
            "value": rng.randint(3, 5),
            "typo": rng.randint(1, 3),
            "ambiguous": rng.randint(1, 2),
            "missing2b": rng.randint(1, 3),
            "missingbooks": rng.randint(1, 3),
            "invalid": rng.randint(1, 4),
            "negative": rng.randint(1, 3),
            "inject": rng.randint(1, 2),
            "formats": rng.randint(5, 20),
        }
        if cp1252:
            faults["cp1252_rupee"] = rng.randint(2, 5)
            # cp1252 cannot encode the UTF-8 rupee symbol in formats; keep formats ASCII-safe by omitting rupee
            faults.pop("formats", None)

        name = f"h{i + 1:02d}_seed{seed}"
        encoding = "cp1252" if cp1252 else "utf-8"
        reg_b, g2b_b, expected = gen.build_case(rows, seed, faults, portal_headers=portal, encoding=encoding)
        case_dir = HELDOUT_DIR / name
        gen.write_case(case_dir, reg_b, g2b_b, expected)
        (case_dir / "run.json").write_text(
            json.dumps({"approve": "all", "answers": "auto"}, indent=2) + "\n", encoding="utf-8"
        )

    cmd = [
        sys.executable,
        str(REPO / "scripts" / "run_suite.py"),
        "--cases-dir",
        str(HELDOUT_DIR),
        "--label",
        "heldout",
    ]
    if args.live:
        cmd.append("--live")
    if args.model:
        cmd += ["--model", args.model]
    if args.budget_usd is not None:
        cmd += ["--budget-usd", str(args.budget_usd)]

    proc = subprocess.run(cmd, cwd=REPO)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
