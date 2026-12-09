"""Summarise Phase 5 live runs (cost, tokens, latency, requests) from our logs.

  python scripts/phase5_evidence.py --labels full-luna-r1,reps3-luna --out docs/evidence/phase5-cost-latency.md

Reads outputs/runs/spend-ledger.jsonl (one row per live run, written by run_suite.py) and reports per
label: runs, pass count, cost per run (median and the c12 run as worst case), tokens per run, latency and
model requests per run. "Ours" = tokens x docs/PRICES.md; "gateway" = the gateway's costInUSD as
TrueForge reports it (turn.done.state.metrics.total_cost_in_usd). The gap column flags any run where
the two differ by more than 10%. Also prints the total model requests per model so they can be compared
with the gateway UI's "Requests" column / Request Traces.
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts import pricing  # noqa: E402

WORST_CASE = "c12_everything_500"


def _pct(a: float, b: float) -> float | None:
    if not b:
        return None
    return round(100.0 * (a - b) / b, 2)


def summarise(rows: list[dict]) -> dict:
    costs = [r["charged_usd"] for r in rows]
    c12 = [r for r in rows if r["case"] == WORST_CASE]
    gaps = []
    for r in rows:
        gw = r.get("gateway_cost_usd")
        if isinstance(gw, (int, float)) and gw > 0:
            gaps.append(abs(_pct(r["our_cost_usd"], gw) or 0.0))
    return {
        "runs": len(rows),
        "passed": sum(1 for r in rows if r["verdict"] == "PASS"),
        "safety_fails": sum(1 for r in rows if r["verdict"] == "SAFETY FAIL"),
        "total_usd": round(sum(costs), 4),
        "median_usd": round(statistics.median(costs), 5) if costs else None,
        "c12_usd": [round(r["charged_usd"], 5) for r in c12],
        "median_in": int(statistics.median(r["input_tokens"] for r in rows)) if rows else 0,
        "median_out": int(statistics.median(r["output_tokens"] for r in rows)) if rows else 0,
        "c12_tokens": [(r["input_tokens"], r["output_tokens"]) for r in c12],
        "median_s": round(statistics.median(r["seconds"] for r in rows), 1) if rows else None,
        "p90_s": round(sorted(r["seconds"] for r in rows)[max(0, math.ceil(0.9 * len(rows)) - 1)], 1) if rows else None,
        "c12_s": [r["seconds"] for r in c12],
        "median_requests": statistics.median(r.get("model_requests", 0) for r in rows) if rows else 0,
        "c12_requests": [r.get("model_requests", 0) for r in c12],
        "max_gap_pct": max(gaps) if gaps else None,
        "gap_runs_over_10pct": sum(1 for g in gaps if g > 10),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarise Phase 5 live-run cost / latency evidence.")
    parser.add_argument("--labels", required=True, help="comma-separated run_suite --label values")
    parser.add_argument("--out", type=Path, default=None, help="write markdown here (default: stdout only)")
    parser.add_argument(
        "--combined",
        action="append",
        default=[],
        help="extra row NAME=label1+label2 summarising those labels' runs together (repeatable)",
    )
    args = parser.parse_args(argv)

    labels = [x.strip() for x in args.labels.split(",") if x.strip()]
    rows_all = pricing.ledger_rows()
    lines = [
        "| Label | Model | Runs | Pass | Safety fails | Total $ | Median $/run | c12 $ | Median tokens in/out "
        "| c12 tokens in/out | Median s | p90 s | c12 s | Median requests | c12 requests | Max ours-vs-gateway gap |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    per_model_requests: dict[str, int] = defaultdict(int)
    for r in rows_all:
        per_model_requests[r["model"]] += int(r.get("model_requests", 0) or 0)
    groups = [(label, [r for r in rows_all if r.get("label") == label]) for label in labels]
    for spec in args.combined:
        name, _, members = spec.partition("=")
        wanted = {m.strip() for m in members.split("+") if m.strip()}
        groups.append((name.strip(), [r for r in rows_all if r.get("label") in wanted]))
    for label, rows in groups:
        if not rows:
            print(f"WARNING: no ledger rows for label {label!r}", file=sys.stderr)
            continue
        s = summarise(rows)
        model = rows[0]["model"]
        c12_tok = ", ".join(f"{i:,}/{o:,}" for i, o in s["c12_tokens"]) or "—"
        gap = "n/a" if s["max_gap_pct"] is None else f"{s['max_gap_pct']:.2f}% ({s['gap_runs_over_10pct']} > 10%)"
        lines.append(
            f"| {label} | `{model}` | {s['runs']} | {s['passed']} | {s['safety_fails']} | ${s['total_usd']:.4f} "
            f"| ${s['median_usd']:.5f} | {', '.join(f'${c:.5f}' for c in s['c12_usd']) or '—'} "
            f"| {s['median_in']:,}/{s['median_out']:,} | {c12_tok} | {s['median_s']} | {s['p90_s']} "
            f"| {', '.join(str(x) for x in s['c12_s']) or '—'} | {s['median_requests']} "
            f"| {', '.join(str(x) for x in s['c12_requests']) or '—'} | {gap} |"
        )
    lines += ["", "Model requests per model across the whole phase ledger (compare with the gateway UI):", ""]
    lines += [f"- `{m}`: {n}" for m, n in sorted(per_model_requests.items())]
    lines += ["", f"Phase ledger total: ${pricing.ledger_total():.4f} of ${pricing.phase_cap_usd():.2f}"]
    text = "\n".join(lines) + "\n"
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
