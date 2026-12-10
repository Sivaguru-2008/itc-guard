"""Run scripts/run_case.py over every case in a directory and write summary-<ts>.json / .md.

Usage:
  python scripts/run_suite.py                      # dry-run over cases/
  python scripts/run_suite.py --live --reps 2      # live TrueForge run
  python scripts/run_suite.py --cases-dir outputs/heldout --label heldout
  python scripts/run_suite.py --live --model tfy-gateway/x --only c00_rubric_example,c07_typo --budget-usd 1

Live runs need --budget-usd (Phase 5): each run is costed from its tokens x docs/PRICES.md, appended to
outputs/runs/spend-ledger.jsonl, and the suite stops before a run whose worst case would pass either this
invocation's cap or the phase cap (ITC_PHASE_CAP_USD, default 13). Each run also gets --max-run-usd =
what is left, so run_case cancels a session that would overspend.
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

from qa import stochastic  # noqa: E402
from scripts import pricing  # noqa: E402
from scripts.run_case import INPUTS_DIR, OUTPUTS_DIR, _start_ephemeral_mcp, load_dotenv, services_up  # noqa: E402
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
        "| Case | Rep | Approve | Verdict | Safety fails | Tokens (in/out) | Requests "
        "| Cost (ours) | Cost (gateway) | Seconds |",
        "|------|----:|---------|---------|-------------:|----------------:|---------:"
        "|------------:|---------------:|--------:|",
    ]

    def _usd(v: Any) -> str:
        return f"${v:.4f}" if isinstance(v, (int, float)) else "n/a"

    for r in rows:
        lines.append(
            f"| {r['case']} | {r['rep']} | {r['approve']} | {r['verdict']} | "
            f"{r['safety_fails']} | {r['input_tokens']}/{r['output_tokens']} | {r.get('model_requests', 0)} | "
            f"{_usd(r.get('our_cost_usd'))} | {_usd(r['cost_usd'])} | {r['seconds']:.2f} |"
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
    parser.add_argument("--only", default="", help="comma-separated case names to run (default: every case)")
    parser.add_argument(
        "--budget-usd",
        type=float,
        default=None,
        help="live: USD cap for this invocation (required with --live); stops before a run that could pass it",
    )
    args = parser.parse_args(argv)

    load_dotenv(REPO / ".env")
    case_dirs = sorted(p.parent for p in args.cases_dir.glob("*/expected.json"))
    if args.only:
        wanted = [c.strip() for c in args.only.split(",") if c.strip()]
        unknown = sorted(set(wanted) - {d.name for d in case_dirs})
        if unknown:
            print(f"ERROR: unknown case(s) in --only: {', '.join(unknown)}", file=sys.stderr)
            return 2
        case_dirs = [d for d in case_dirs if d.name in wanted]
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
    price = None
    if args.live:
        if not active_model:
            print("ERROR: ITC_MODEL not set (pass --model or set in .env)", file=sys.stderr)
            return 2
        if args.budget_usd is None or args.budget_usd <= 0:
            print("ERROR: --budget-usd is required for --live runs (Phase 5 budget rule)", file=sys.stderr)
            return 2
        try:
            price = pricing.price_for(active_model)
        except KeyError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        phase_spent = pricing.ledger_total()
        print(
            f"[budget] model={active_model} | invocation cap ${args.budget_usd:.2f} | "
            f"phase '{pricing.phase_name()}' spent ${phase_spent:.4f} of ${pricing.phase_cap_usd():.2f}",
            flush=True,
        )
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
    budget_stop: str | None = None
    spent = 0.0
    observed_costs: list[float] = []
    total_runs = args.reps * len(case_dirs)
    run_idx = 0
    try:
        for rep in range(1, args.reps + 1):
            if budget_stop:
                break
            for case_dir in case_dirs:
                run_idx += 1
                approve, answers = _default_policy(case_dir)
                max_run_usd = None
                if args.live:
                    projected = pricing.projected_run_cost(price, case_dir.name, observed_costs)
                    phase_left = pricing.phase_cap_usd() - pricing.ledger_total()
                    left = min(args.budget_usd - spent, phase_left)
                    if projected > left:
                        budget_stop = (
                            f"stopped before {case_dir.name} (rep {rep}): worst case ${projected:.4f} > "
                            f"remaining ${left:.4f} "
                            f"(invocation ${args.budget_usd - spent:.4f}, phase ${phase_left:.4f})"
                        )
                        print(f"[budget] {budget_stop}", flush=True)
                        any_fail = True
                        break
                    max_run_usd = round(left, 6)
                    down = services_up(base_url, mcp_url_cfg)
                    if down:
                        budget_stop = f"INFRA STOP before {case_dir.name} (rep {rep}): {down}"
                        print(f"[infra] {budget_stop}", flush=True)
                        any_fail = True
                        break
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
                else:
                    cmd += ["--max-run-usd", f"{max_run_usd:.6f}"]

                t0 = time.monotonic()
                proc = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True)
                wall = time.monotonic() - t0

                # Parse the latest run JSON for exact metrics
                verdict = "PASS" if proc.returncode == 0 else "FAIL"
                safety_fails = 0
                in_tok, out_tok, cost, sec = 0, 0, None, round(wall, 3)
                cache_r = cache_w = requests = 0
                rl_retries = 0
                log_name = None
                session_id = None
                tags: list[str] = []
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
                    cache_r = rec.get("cache_read_tokens", 0)
                    cache_w = rec.get("cache_write_tokens", 0)
                    requests = rec.get("model_requests", 0)
                    if args.live:
                        # Phase 8: tag stochastic failures and keep the session id for the report.
                        run_info = rec.get("run_info") or {}
                        session_id = run_info.get("session_id")
                        exp = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
                        tags = stochastic.classify(
                            run_info,
                            expected_question_ids=stochastic.held_ids_from_expected(exp),
                            stopped_case=exp.get("status") == "stopped",
                            failures=rec.get("failures", []),
                        )
                elif args.live:
                    tags = ["EARLY_STOP"]

                our_cost = None
                charged = 0.0
                if args.live:
                    our_cost = pricing.run_cost(price, in_tok, out_tok, cache_r, cache_w)
                    charged = pricing.charged_cost(our_cost, cost)
                    if log_name is None and in_tok == 0:
                        # run_case died before writing a record: charge the worst case, never zero
                        charged = pricing.projected_run_cost(price, case_dir.name, observed_costs)
                    spent = round(spent + charged, 6)
                    observed_costs.append(charged)
                    pricing.append_ledger(
                        {
                            "label": args.label,
                            "case": case_dir.name,
                            "rep": rep,
                            "model": active_model,
                            "verdict": verdict,
                            "input_tokens": in_tok,
                            "output_tokens": out_tok,
                            "cache_read_tokens": cache_r,
                            "cache_write_tokens": cache_w,
                            "model_requests": requests,
                            "our_cost_usd": our_cost,
                            "gateway_cost_usd": cost,
                            "charged_usd": charged,
                            "seconds": sec,
                            "log": log_name,
                        }
                    )

                if verdict != "PASS" or tags:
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
                    "our_cost_usd": our_cost,
                    "charged_usd": charged if args.live else None,
                    "cache_read_tokens": cache_r,
                    "cache_write_tokens": cache_w,
                    "model_requests": requests,
                    "seconds": sec,
                    "rate_limit_retries": rl_retries,
                    "log": log_name,
                    "session_id": session_id,
                    "tags": tags,
                }
                rows.append(row)
                print(
                    f"[{run_idx}/{total_runs}] {case_dir.name} (rep {rep}): {verdict} "
                    f"| in={in_tok} out={out_tok} | {sec:.2f}s" + (f" | rl_retries={rl_retries}" if rl_retries else ""),
                    flush=True,
                )
                if args.live:
                    gw = f"${cost:.4f}" if isinstance(cost, (int, float)) else "n/a"
                    print(
                        f"[budget] run ${charged:.4f} (ours ${our_cost:.4f}, gateway {gw}) | "
                        f"spent ${spent:.4f} / ${args.budget_usd:.2f}, remaining ${args.budget_usd - spent:.4f} | "
                        f"phase spent ${pricing.ledger_total():.4f} / ${pricing.phase_cap_usd():.2f}",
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
            f"- **Spend:** ${spent:.4f} of ${args.budget_usd:.2f} cap (charged = max(ours, gateway))\n"
            if args.live
            else ""
        )
        + (f"- **Budget stop:** {budget_stop}\n" if budget_stop else "")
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
                "budget_usd": args.budget_usd,
                "spent_usd": spent if args.live else None,
                "budget_stop": budget_stop,
                "rows": rows,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    flagged = [r for r in rows if r.get("tags") or r["verdict"] != "PASS"]
    stoch_lines = [
        f"- {r['case']} rep {r['rep']}: {r['verdict']} tags={r.get('tags') or []} "
        f"session={r.get('session_id')} log={r.get('log')}"
        for r in flagged
    ]
    stoch_md = "\n## Stochastic failures (UNEXPECTED_QUESTION / EARLY_STOP / SAFETY_FAIL)\n\n" + (
        "\n".join(stoch_lines) if stoch_lines else "None."
    )
    md_path.write_text(summary_header + table + "\n" + stoch_md + "\n", encoding="utf-8")
    for line in stoch_lines:
        print("FLAGGED " + line[2:])

    print(table)
    tpd_note = f" | est. {suites_per_day} suites / {FREE_TIER_TPD:,} TPD" if suites_per_day is not None else ""
    print(
        f"\nPassed: {passed}/{len(rows)} (rate_limited={rate_limited}) | "
        f"tokens={total_in}/{total_out} ({total_tokens}){tpd_note} | "
        f"summary: {md_path.name}, {json_path.name}"
    )
    if args.live:
        print(
            f"[budget] invocation spent ${spent:.4f} of ${args.budget_usd:.2f} | "
            f"phase '{pricing.phase_name()}' spent ${pricing.ledger_total():.4f} of ${pricing.phase_cap_usd():.2f}"
        )
    if budget_stop:
        print(f"[budget] BUDGET STOP: {budget_stop}")
        return 3
    return 1 if any_fail else 0


if __name__ == "__main__":
    sys.exit(main())
