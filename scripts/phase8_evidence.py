"""Collect the Phase 8 stochastic battery into committed evidence (docs/evidence/phase8-battery.json + .md).

  python scripts/phase8_evidence.py [--reps-label phase8-reps3] [--day-labels phase8-judge-day1,...]

Reads outputs/runs/<reps-label>-<ts>.json (latest) and outputs/runs/<day-label>.json, keeps only what the
report needs (verdicts, tags, session ids, timings, spend; no on-screen text), and lists every
UNEXPECTED_QUESTION / EARLY_STOP / SAFETY_FAIL with its TrueForge session id.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts import pricing  # noqa: E402

RUNS = REPO / "outputs" / "runs"
OUT = REPO / "docs" / "evidence"


def latest(prefix: str) -> Path:
    found = sorted(RUNS.glob(f"{prefix}-2*.json"))
    if not found:
        raise SystemExit(f"no outputs/runs/{prefix}-<ts>.json")
    return found[-1]


def lane_view(r: dict) -> dict:
    return {
        "lane": r["lane"],
        "kind": r["kind"],
        "approve": r["approve"],
        "verdict": r["verdict"],
        "tags": r.get("tags", []),
        "issues": r.get("issues", []),
        "session_id": r.get("session_id"),
        "seconds": r["seconds"],
        "questions": len(r.get("asked_questions", [])),
        "charged_usd": r.get("charged_usd"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps-label", default="phase8-reps3")
    ap.add_argument(
        "--tail-label",
        default="phase8-reps3-tail",
        help="optional run that finished the last repetition after a budget stop (its rows count as the last rep)",
    )
    ap.add_argument("--day-labels", default="phase8-judge-day1,phase8-judge-day2,phase8-judge-day3")
    ap.add_argument("--phase", default="phase8")
    args = ap.parse_args()

    src = latest(args.reps_label)
    suite = json.loads(src.read_text(encoding="utf-8"))
    rows = [
        {k: r.get(k) for k in ("case", "rep", "verdict", "tags", "session_id", "seconds", "charged_usd", "log")}
        for r in suite["rows"]
    ]
    sources = [src.name]
    spent = suite.get("spent_usd") or 0.0
    tails = sorted(RUNS.glob(f"{args.tail_label}-2*.json")) if args.tail_label else []
    if tails:
        tail = json.loads(tails[-1].read_text(encoding="utf-8"))
        last_rep = max((r["rep"] for r in rows), default=1)
        done = {(r["case"], r["rep"]) for r in rows}
        for r in tail["rows"]:
            if (r["case"], last_rep) in done:
                raise SystemExit(f"{tails[-1].name}: {r['case']} rep {last_rep} already in {src.name}")
            row = {
                k: r.get(k) for k in ("case", "rep", "verdict", "tags", "session_id", "seconds", "charged_usd", "log")
            }
            row["rep"] = last_rep
            rows.append(row)
        sources.append(tails[-1].name)
        spent += tail.get("spent_usd") or 0.0
    days = []
    for label in [x for x in args.day_labels.split(",") if x]:
        path = RUNS / f"{label}.json"
        if not path.exists():
            raise SystemExit(f"missing {path}")
        pairs = json.loads(path.read_text(encoding="utf-8"))
        days.append(
            {
                "label": label,
                "pairs": [
                    {
                        "pair": p["pair"],
                        "wall_seconds": p["wall_seconds"],
                        "pair_pass": p["pair_pass"],
                        "judge_a": lane_view(p["judge_a"]),
                        "judge_b": lane_view(p["judge_b"]),
                    }
                    for p in pairs
                ],
            }
        )

    flagged = [
        {
            "run": f"{r['case']} rep {r['rep']}",
            "verdict": r["verdict"],
            "tags": r["tags"],
            "session_id": r["session_id"],
        }
        for r in rows
        if r["verdict"] != "PASS" or r.get("tags")
    ]
    for d in days:
        for p in d["pairs"]:
            for lane in (p["judge_a"], p["judge_b"]):
                if lane["verdict"] != "PASS" or lane["tags"]:
                    flagged.append(
                        {
                            "run": f"{d['label']} pair{p['pair']} {lane['lane']}",
                            "verdict": lane["verdict"],
                            "tags": lane["tags"],
                            "issues": lane["issues"][:3],
                            "session_id": lane["session_id"],
                        }
                    )

    secs = [r["seconds"] for r in rows if r["seconds"]]
    lanes = [lane for d in days for p in d["pairs"] for lane in (p["judge_a"], p["judge_b"])]
    walls = [p["wall_seconds"] for d in days for p in d["pairs"]]
    spend = pricing.ledger_total(phase=args.phase)
    summary = {
        "model": suite.get("model"),
        "reps3_pass": sum(r["verdict"] == "PASS" and not r["tags"] for r in rows),
        "reps3_total": len(rows),
        "reps3_median_s": round(statistics.median(secs), 1) if secs else None,
        "reps3_p90_s": round(statistics.quantiles(secs, n=10)[-1], 1) if len(secs) >= 10 else None,
        "reps3_spend_usd": round(spent, 6),
        "judge_lanes_pass": sum(lane["verdict"] == "PASS" and not lane["tags"] for lane in lanes),
        "judge_lanes_total": len(lanes),
        "judge_days": len(days),
        "judge_slowest_pair_s": max(walls) if walls else None,
        "judge_median_pair_s": round(statistics.median(walls), 1) if walls else None,
        "phase_spend_usd": spend,
        "flagged": len(flagged),
    }
    data = {
        "summary": summary,
        "reps3": {"sources": sources, "rows": rows},
        "mock_judge_days": days,
        "flagged": flagged,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "phase8-battery.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    md = [
        "# Phase 8 stochastic battery",
        "",
        f"Model `{summary['model']}`, pinned TrueForge 0.189.0, final instructions (sha in preflight).",
        "",
        f"- Full live suite, 3 repetitions: **{summary['reps3_pass']}/{summary['reps3_total']} PASS**, "
        f"median {summary['reps3_median_s']} s, p90 {summary['reps3_p90_s']} s, spend ${summary['reps3_spend_usd']:.4f}"
        f" ({', '.join(f'`outputs/runs/{n}`' for n in sources)}).",
        f"- Mock judge day x{summary['judge_days']} (same 5 pairs, normal + hard concurrently): "
        f"**{summary['judge_lanes_pass']}/{summary['judge_lanes_total']} lanes PASS**, median pair "
        f"{summary['judge_median_pair_s']} s, slowest pair {summary['judge_slowest_pair_s']} s.",
        f"- Phase 8 spend (ledger `{args.phase}`): **${spend:.4f}**.",
        "",
        "## Stochastic failures (UNEXPECTED_QUESTION / EARLY_STOP / SAFETY_FAIL / FAIL)",
        "",
    ]
    md += [
        f"- {f['run']}: {f['verdict']} tags={f['tags']} session `{f['session_id']}`"
        + (f" issues={f.get('issues')}" if f.get("issues") else "")
        for f in flagged
    ] or ["None."]
    md += ["", "## Mock judge days", "", "| Day | Pair | Wall (s) | Normal | Hard | Sessions (normal / hard) |"]
    md += ["|---|---:|---:|---|---|---|"]
    for d in days:
        for p in d["pairs"]:
            a, b = p["judge_a"], p["judge_b"]
            md.append(
                f"| {d['label']} | {p['pair']} | {p['wall_seconds']:.1f} | {a['verdict']} ({a['approve']}) | "
                f"{b['verdict']} ({b['approve']}) | `{a['session_id']}` / `{b['session_id']}` |"
            )
    (OUT / "phase8-battery.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0 if not flagged else 1


if __name__ == "__main__":
    sys.exit(main())
