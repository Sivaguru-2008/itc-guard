r"""Repeatable non-LLM local QA suite for ITC Guard (`.\make.ps1 qa-local`).

Runs 13 isolated verification checks using temporary databases/directories so workspace
`outputs/itc.db` and `inputs/` are never mutated, and writes concise JSON + Markdown summaries
under `outputs/runs/`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def _sha256_or_none(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_step(
    name: str,
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    proc = subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True)
    elapsed = round(time.monotonic() - t0, 2)
    status = "PASS" if proc.returncode == 0 else "FAIL"
    out_lines = [ln for ln in (proc.stdout + "\n" + proc.stderr).splitlines() if ln.strip()]
    tail = "\n".join(out_lines[-6:]) if out_lines else ""
    return {
        "name": name,
        "status": status,
        "returncode": proc.returncode,
        "seconds": elapsed,
        "command": " ".join(cmd),
        "summary": tail,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run full non-LLM local QA verification suite.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO / "outputs" / "runs",
        help="directory for qa-local JSON and Markdown summaries",
    )
    args = parser.parse_args(argv)

    py = sys.executable
    ruff_bin = shutil.which("ruff")
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    prod_db = REPO / "outputs" / "itc.db"
    db_before = _sha256_or_none(prod_db)

    checks: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="itc_qa_local_") as td:
        tmp = Path(td)
        iso_db = tmp / "isolated_clean.db"
        iso_inputs = tmp / "isolated_inputs"
        iso_inputs.mkdir(parents=True, exist_ok=True)

        # Ensure subprocesses never touch workspace outputs/itc.db via env defaults
        clean_env = dict(os.environ)
        clean_env["ITC_DB_PATH"] = str(iso_db)

        pytest_suites = [
            ("1. Gold 19-case suite", ["tests/test_cases.py"]),
            (
                "2. Core unit & config tests",
                [
                    "tests/test_gstin.py",
                    "tests/test_normalise.py",
                    "tests/test_rules.py",
                    "tests/test_server.py",
                    "tests/test_random.py",
                    "tests/test_runner_rate_limit.py",
                    "tests/test_timing.py",
                    "tests/test_setup_agent.py",
                    "tests/test_preflight.py",
                ],
            ),
            ("3. Financial oracle verification", ["tests/oracle/test_financial_correctness.py"]),
            ("4. Synthetic generation & generated suite", ["tests/generators/test_generated_suite.py"]),
            ("5. Adversarial edge-case suite", ["tests/test_adversarial_edge_cases.py"]),
            ("6. Metamorphic invariant suite", ["tests/test_metamorphic.py"]),
            ("7. Offline MCP integration suite", ["tests/test_mcp_integration.py"]),
            ("8. Audit integrity & checkpoint suite", ["tests/test_audit_integrity.py"]),
            ("9. Recovery & P1-7 reset suite", ["tests/test_recovery.py"]),
            ("10. Security, safety & concurrency suite", ["tests/test_security_and_safety.py"]),
            ("11. Blind held-out 30-case suite", ["tests/test_blind_evaluation.py"]),
        ]

        for idx, (label, paths) in enumerate(pytest_suites):
            basetemp = tmp / f"pytest_{idx}"
            cmd = [py, "-m", "pytest", "-q", f"--basetemp={basetemp}", *paths]
            checks.append(_run_step(label, cmd, env=clean_env))

        # 12. Linting and formatting
        if ruff_bin is None:
            checks.append(
                {
                    "name": "12. Ruff lint & format check",
                    "status": "FAIL",
                    "returncode": 127,
                    "seconds": 0.0,
                    "command": "ruff check . && ruff format --check .",
                    "summary": "ruff binary not found on PATH",
                }
            )
        else:
            t0 = time.monotonic()
            p1 = subprocess.run([ruff_bin, "check", "."], cwd=REPO, capture_output=True, text=True)
            p2 = subprocess.run([ruff_bin, "format", "--check", "."], cwd=REPO, capture_output=True, text=True)
            elapsed = round(time.monotonic() - t0, 2)
            ok = p1.returncode == 0 and p2.returncode == 0
            checks.append(
                {
                    "name": "12. Ruff lint & format check",
                    "status": "PASS" if ok else "FAIL",
                    "returncode": 0 if ok else 1,
                    "seconds": elapsed,
                    "command": "ruff check . && ruff format --check .",
                    "summary": (p1.stdout + p1.stderr + "\n" + p2.stdout + p2.stderr).strip(),
                }
            )

        # 13. Non-LLM local preflight + setup_agent static config validation (isolated DB/inputs)
        # Create an isolated clean demo state (same way demo_reset does) before running preflight --local.
        from scripts.demo_reset import reset as reset_demo_state

        reset_demo_state(db_path=iso_db, inputs=iso_inputs)
        checks.append(
            _run_step(
                "13. Non-LLM preflight & config check",
                [
                    py,
                    "scripts/preflight.py",
                    "--local",
                    "--json",
                    "--db",
                    str(iso_db),
                    "--inputs-dir",
                    str(iso_inputs),
                ],
                env=clean_env,
            )
        )

    db_after = _sha256_or_none(prod_db)
    db_untouched = db_before == db_after
    if not db_untouched:
        checks.append(
            {
                "name": "Workspace DB isolation check",
                "status": "FAIL",
                "returncode": 1,
                "seconds": 0.0,
                "command": "sha256(outputs/itc.db)",
                "summary": f"outputs/itc.db changed during qa-local! before={db_before}, after={db_after}",
            }
        )

    pass_count = sum(1 for c in checks if c["status"] == "PASS")
    fail_count = sum(1 for c in checks if c["status"] == "FAIL")
    total_sec = round(sum(float(c["seconds"]) for c in checks), 2)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

    report = {
        "timestamp_utc": ts,
        "overall_status": "PASS" if fail_count == 0 else "FAIL",
        "llm_live_status": "BLOCKED (0 LLM calls made in qa-local)",
        "workspace_db_untouched": db_untouched,
        "counts": {"pass": pass_count, "fail": fail_count, "total": len(checks)},
        "total_seconds": total_sec,
        "checks": checks,
    }

    md_lines = [
        f"# ITC Guard `qa-local` Summary ({ts})",
        "",
        f"- **Overall Local Status:** **{report['overall_status']}** "
        f"({pass_count}/{len(checks)} passed, {fail_count} failed, {total_sec:.2f}s)",
        f"- **Live TrueForge / LLM Status:** {report['llm_live_status']}",
        f"- **Workspace `outputs/itc.db` Untouched:** `{db_untouched}`",
        "",
        "| Check | Status | Seconds | Tail / Summary |",
        "|-------|--------|--------:|----------------|",
    ]
    for c in checks:
        one_line = c["summary"].replace("\n", " | ").replace("|", "/")[:120]
        md_lines.append(f"| {c['name']} | **{c['status']}** | {c['seconds']:.2f} | `{one_line}` |")
    md_text = "\n".join(md_lines) + "\n"

    for fname in (f"qa-local-{ts}.json", "qa-local-latest.json"):
        (out_dir / fname).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for fname in (f"qa-local-{ts}.md", "qa-local-latest.md"):
        (out_dir / fname).write_text(md_text, encoding="utf-8")

    for c in checks:
        print(f"{c['status']:4s} | {c['seconds']:6.2f}s | {c['name']}")
    print(f"Summary written to {out_dir / 'qa-local-latest.md'} ({pass_count}/{len(checks)} PASS)")
    return 0 if fail_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
