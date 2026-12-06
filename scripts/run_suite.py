"""Run scripts/run_case.py over every case in a directory and write summary-<ts>.json / .md.

Usage:
  python scripts/run_suite.py                      # dry-run over cases/
  python scripts/run_suite.py --live --reps 2      # live TrueForge run
  python scripts/run_suite.py --cases-dir outputs/heldout --label heldout
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.run_case import INPUTS_DIR, OUTPUTS_DIR, _start_ephemeral_mcp, load_dotenv  # noqa: E402
from scripts.setup_agent import setup_agent  # noqa: E402

FREE_TIER_TPD = 200_000
LIVE_CASE_GAP_S = 5.0


def _default_policy(case_dir: Path) -> tuple[str, str]:
    run_cfg = case_dir / "run.json"
    if run_cfg.exists():
        data = json.loads(run_cfg.read_text(encoding="utf-8"))
        return str(data.get("approve", "all")), str(data.get("answers", "auto"))
    return "all", "auto"


def _render_table(rows: list[dict[str, Any]]) -> str:
    lines = [
        "| Case | Rep | Approve | Verdict | Safety fails | Tokens (in/out) | Cost | Seconds |",
        "|------|----:|---------|---------|-------------:|----------------:|-----:|--------:|",
    ]
    for r in rows:
        cost_str = f"${r['cost_usd']:.4f}" if isinstance(r["cost_usd"], (int, float)) else "n/a"
        lines.append(
            f"| {r['case']} | {r['rep']} | {r['approve']} | {r['verdict']} | "
            f"{r['safety_fails']} | {r['input_tokens']}/{r['output_tokens']} | {cost_str} | {r['seconds']:.2f} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run ITC Guard test suite over all cases.")
    parser.add_argument("--cases-dir", type=Path, default=REPO / "cases")
    parser.add_argument("--live", action="store_true", help="run against live TrueForge agent instead of --dry-run")
    parser.add_argument("--model", default=None, help="override ITC_MODEL env var for live runs")
    parser.add_argument("--reps", type=int, default=1, help="repetitions per case")
    parser.add_argument("--label", default="summary", help="prefix for outputs/runs/<label>-<ts>.json/.md")
    parser.add_argument("--gap", type=float, default=LIVE_CASE_GAP_S, help="seconds to sleep between live cases")
    args = parser.parse_args(argv)

    load_dotenv(REPO / ".env")
    case_dirs = sorted(p.parent for p in args.cases_dir.glob("*/expected.json"))
    if not case_dirs:
        print(f"ERROR: no cases found in {args.cases_dir}", file=sys.stderr)
        return 2

    runs_dir = OUTPUTS_DIR / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    db_path = OUTPUTS_DIR / "itc.db"

    env = dict(os.environ)
    if args.model:
        env["ITC_MODEL"] = args.model
    active_model = env.get("ITC_MODEL", "").strip()

    server = None
    thread = None
    mcp_url = None
    if args.live:
        if not active_model:
            print("ERROR: ITC_MODEL not set (pass --model or set in .env)", file=sys.stderr)
            return 2
        base_url = env.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
        token = env.get("TRUEFORGE_TOKEN", "").strip() or None
        mcp_url_cfg = env.get("ITC_MCP_URL", "http://127.0.0.1:8765/mcp").strip()
        action, aid = setup_agent(
            base_url=base_url,
            token=token,
            model_name=active_model,
            mcp_url=mcp_url_cfg,
        )
        print(f"[setup_agent] {action} itc-guard (id={aid}) -> model={active_model}", flush=True)
    else:
        # Fresh DB for a clean suite dry-run, using one shared ephemeral MCP server
        if db_path.exists():
            db_path.unlink()
        mcp_url, server, thread = _start_ephemeral_mcp(INPUTS_DIR, OUTPUTS_DIR, db_path)

    rows: list[dict[str, Any]] = []
    any_fail = False
    total_runs = args.reps * len(case_dirs)
    run_idx = 0
    try:
        for rep in range(1, args.reps + 1):
            for case_dir in case_dirs:
                run_idx += 1
                approve, answers = _default_policy(case_dir)
                cmd = [
                    sys.executable,
                    str(REPO / "scripts" / "run_case.py"),
                    "--case",
                    case_dir.name,
                    "--cases-dir",
                    str(args.cases_dir),
                    "--approve",
                    approve,
                    "--answers",
                    answers,
                ]
                if not args.live:
                    cmd += ["--dry-run", "--mcp-url", mcp_url, "--db", str(db_path)]

                t0 = time.monotonic()
                proc = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True)
                wall = time.monotonic() - t0

                # Parse the latest run JSON for exact metrics
                verdict = "PASS" if proc.returncode == 0 else "FAIL"
                safety_fails = 0
                in_tok, out_tok, cost, sec = 0, 0, None, round(wall, 3)
                rl_retries = 0
                log_name = None
                for part in proc.stdout.strip().split("|"):
                    p = part.strip()
                    if p.startswith("log="):
                        log_name = p.split("=", 1)[1].strip()
                if log_name and (runs_dir / log_name).exists():
                    rec = json.loads((runs_dir / log_name).read_text(encoding="utf-8"))
                    verdict = rec.get("verdict", verdict)
                    safety_fails = sum(1 for f in rec.get("failures", []) if "SAFETY FAIL" in f)
                    in_tok = rec.get("input_tokens", 0)
                    out_tok = rec.get("output_tokens", 0)
                    cost = rec.get("cost_usd")
                    sec = rec.get("seconds", sec)
                    rl_retries = rec.get("rate_limit_retries", 0)

                if verdict != "PASS":
                    any_fail = True
                row = {
                    "case": case_dir.name,
                    "rep": rep,
                    "model": active_model if args.live else "dry-run",
                    "approve": approve,
                    "verdict": verdict,
                    "safety_fails": safety_fails,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "total_tokens": in_tok + out_tok,
                    "cost_usd": cost,
                    "seconds": sec,
                    "rate_limit_retries": rl_retries,
                    "log": log_name,
                }
                rows.append(row)
                print(
                    f"[{run_idx}/{total_runs}] {case_dir.name} (rep {rep}): {verdict} "
                    f"| in={in_tok} out={out_tok} | {sec:.2f}s" + (f" | rl_retries={rl_retries}" if rl_retries else ""),
                    flush=True,
                )
                if args.live and run_idx < total_runs and args.gap > 0:
                    time.sleep(args.gap)
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=5)

    table = _render_table(rows)
    passed = sum(1 for r in rows if r["verdict"] == "PASS")
    rate_limited = sum(1 for r in rows if r["verdict"] == "RATE_LIMITED")
    total_in = sum(r["input_tokens"] for r in rows)
    total_out = sum(r["output_tokens"] for r in rows)
    total_tokens = total_in + total_out
    per_rep_tokens = (total_tokens / args.reps) if args.reps > 0 else total_tokens
    suites_per_day = round(FREE_TIER_TPD / per_rep_tokens, 2) if per_rep_tokens > 0 else None
    summary_header = (
        f"# ITC Guard Suite Summary ({'live' if args.live else 'dry-run'})\n\n"
        f"- **Timestamp:** {ts}\n"
        f"- **Model:** `{active_model or 'dry-run'}`\n"
        f"- **Cases dir:** `{args.cases_dir}`\n"
        f"- **Passed:** {passed}/{len(rows)} (rate-limited: {rate_limited})\n"
        f"- **Tokens:** {total_in:,} in / {total_out:,} out ({total_tokens:,} total)\n"
        + (
            f"- **Estimated full suites per {FREE_TIER_TPD:,} TPD:** ~{suites_per_day} suites/day "
            f"({per_rep_tokens:,.0f} tokens/suite)\n\n"
            if suites_per_day is not None
            else "\n"
        )
    )
    json_path = runs_dir / f"{args.label}-{ts}.json"
    md_path = runs_dir / f"{args.label}-{ts}.md"
    json_path.write_text(
        json.dumps(
            {
                "timestamp": ts,
                "mode": "live" if args.live else "dry-run",
                "model": active_model if args.live else None,
                "cases_dir": str(args.cases_dir),
                "passed": passed,
                "rate_limited": rate_limited,
                "total": len(rows),
                "total_input_tokens": total_in,
                "total_output_tokens": total_out,
                "total_tokens": total_tokens,
                "estimated_suites_per_200k_tpd": suites_per_day,
                "rows": rows,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    md_path.write_text(summary_header + table + "\n", encoding="utf-8")

    print(table)
    tpd_note = f" | est. {suites_per_day} suites / {FREE_TIER_TPD:,} TPD" if suites_per_day is not None else ""
    print(
        f"\nPassed: {passed}/{len(rows)} (rate_limited={rate_limited}) | "
        f"tokens={total_in}/{total_out} ({total_tokens}){tpd_note} | "
        f"summary: {md_path.name}, {json_path.name}"
    )
    return 1 if any_fail else 0


if __name__ == "__main__":
    sys.exit(main())
