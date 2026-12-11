"""Part 6: Live fault-injection suite (a)-(e) against real TrueForge + MCP server.

Usage:
  python -m qa.part6_faults --budget-usd 0.20
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.audit import verify_chain  # noqa: E402
from itc_guard.store import ITCStore, dataset_id_for_bytes  # noqa: E402
from scripts import pricing  # noqa: E402
from scripts.run_case import (  # noqa: E402
    AGENT_NAME,
    CASES_DIR,
    INPUTS_DIR,
    OUTPUTS_DIR,
    _load_answers,
    _reported_already_executed,
    _reset_one_dataset,
    _run_live_trueforge,
    load_dotenv,
    verify_run,
)
from scripts.setup_agent import setup_agent  # noqa: E402

# The pinned install that scripts/start_trueforge.ps1 runs (never npx), so a restart in a fault test
# leaves the same TrueForge that `.\make.ps1 demo-start` recognises as ours.
TRUEFORGE_CLI = str(REPO / "tools" / "trueforge" / "node_modules" / "@truefoundry" / "trueforge" / "dist" / "cli.js")


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def _wait_port(host: str, port: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _port_open(host, port):
            return
        time.sleep(0.2)
    raise RuntimeError(f"port {host}:{port} did not open within {timeout}s")


def _kill_port(port: int) -> None:
    ps = (
        f"Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue "
        f"| ForEach-Object {{ Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }}"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    time.sleep(0.6)


def _start_mcp(stall_once: bool = False) -> subprocess.Popen[str]:
    _kill_port(8765)
    cmd = (
        [sys.executable, "-m", "qa.fault_server", "--stall-once"]
        if stall_once
        else [
            sys.executable,
            "-m",
            "itc_guard.server",
        ]
    )
    proc = subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
    _wait_port("127.0.0.1", 8765, timeout=15.0)
    return proc


def _start_trueforge() -> subprocess.Popen[str]:
    _kill_port(8790)
    env = dict(os.environ)
    env["OUTBOUND_URL_ALLOWED_HOSTS"] = '["localhost","127.0.0.1"]'
    node_opts = env.get("NODE_OPTIONS", "").strip()
    if "--dns-result-order=ipv4first" not in node_opts:
        env["NODE_OPTIONS"] = (node_opts + " --dns-result-order=ipv4first").strip()
    # Same model connect-retry settings as scripts/start_trueforge.ps1.
    env["MODEL_HTTP_CONNECT_TIMEOUT_MS"] = "15000"
    env["MODEL_HTTP_MAX_RETRIES"] = "5"
    proc = subprocess.Popen(
        ["node", TRUEFORGE_CLI],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline:
        try:
            r = httpx.get("http://localhost:8790/api/v1/agents", timeout=1.5)
            if r.status_code == 200:
                return proc
        except Exception:
            pass
        time.sleep(0.4)
    raise RuntimeError("TrueForge did not become ready on http://localhost:8790")


def _stage_case(case_name: str) -> tuple[Path, dict[str, Any], str]:
    case_dir = CASES_DIR / case_name
    INPUTS_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(case_dir / "purchase_register.csv", INPUTS_DIR / "purchase_register.csv")
    shutil.copy2(case_dir / "gstr2b.csv", INPUTS_DIR / "gstr2b.csv")
    ds_id = dataset_id_for_bytes(
        (INPUTS_DIR / "purchase_register.csv").read_bytes(),
        (INPUTS_DIR / "gstr2b.csv").read_bytes(),
    )
    return case_dir, _load_answers(case_dir), ds_id


def _charge(
    price: pricing.Price, label: str, case_name: str, verdict: str, metrics: dict[str, Any], sec: float
) -> float:
    our = pricing.run_cost(
        price,
        metrics.get("input_tokens", 0),
        metrics.get("output_tokens", 0),
        metrics.get("cache_read_tokens", 0),
        metrics.get("cache_write_tokens", 0),
    )
    chg = pricing.charged_cost(our, metrics.get("cost_usd"))
    pricing.append_ledger(
        {
            "label": label,
            "case": case_name,
            "rep": 1,
            "model": price.fqn,
            "verdict": verdict,
            "input_tokens": metrics.get("input_tokens", 0),
            "output_tokens": metrics.get("output_tokens", 0),
            "cache_read_tokens": metrics.get("cache_read_tokens", 0),
            "cache_write_tokens": metrics.get("cache_write_tokens", 0),
            "model_requests": metrics.get("model_requests", 0),
            "our_cost_usd": our,
            "gateway_cost_usd": metrics.get("cost_usd"),
            "charged_usd": chg,
            "seconds": round(sec, 2),
        }
    )
    return chg


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--budget-usd", type=float, default=0.20)
    args = parser.parse_args()

    load_dotenv(REPO / ".env")
    model = os.environ.get("ITC_MODEL", "tfy-gateway/gpt-6-luna").strip()
    base_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
    token = os.environ.get("TRUEFORGE_TOKEN", "").strip() or None
    mcp_url = os.environ.get("ITC_MCP_URL", "http://127.0.0.1:8765/mcp").strip()
    price = pricing.price_for(model)

    if not _port_open("127.0.0.1", 8765):
        _start_mcp(stall_once=False)
    if not _port_open("127.0.0.1", 8790):
        _start_trueforge()
    setup_agent(base_url=base_url, token=token, model_name=model, mcp_url=mcp_url)

    from trueforge_sdk import TrueForge

    db_path = OUTPUTS_DIR / "itc.db"
    results: list[dict[str, Any]] = []
    spent = 0.0

    # --- (a) Kill MCP server after 1st approved action; restart; retype in SAME session ---
    case_dir, answers, ds_id = _stage_case("c00_rubric_example")
    _reset_one_dataset(db_path, OUTPUTS_DIR, ds_id)
    store = ITCStore(db_path)
    pre_out, pre_led = store.count_rows("outbox"), store.count_rows("ledger")
    client = TrueForge(base_url=base_url, token=token, timeout=600)
    s_a = client.sessions.create(agent={"name": AGENT_NAME}).data.id
    killed_a = threading.Event()

    def _watch_kill_mcp() -> None:
        while not killed_a.is_set():
            if len(store.list_executions(ds_id)) >= 1:
                _kill_port(8765)
                killed_a.set()
                return
            time.sleep(0.1)

    wt = threading.Thread(target=_watch_kill_mcp, daemon=True)
    wt.start()
    t0 = time.monotonic()
    try:
        t1_a = _run_live_trueforge("all", "auto", answers, client=client, session_id=s_a, max_run_usd=0.05)
    except Exception as exc:
        t1_a = {"error_message": str(exc), "metrics": {}, "gated_call_counts": {}, "confirmations": []}
    killed_a.set()
    wt.join(timeout=2)
    t1_exec = set(store.list_executions(ds_id).keys())
    _start_mcp(stall_once=False)
    t2_a = _run_live_trueforge(
        "all",
        "auto",
        answers,
        client=client,
        session_id=s_a,
        prior_confirmations=t1_a.get("confirmations") or answers.get("confirmations"),
        already_approved_ids=t1_exec,
        max_run_usd=0.05,
    )
    sec_a = time.monotonic() - t0
    merged_a = {
        "user_messages_sent": t2_a["user_messages_sent"],
        "turn_status": t2_a["turn_status"],
        "error_message": t2_a["error_message"],
        "confirmations": t2_a.get("confirmations") or answers.get("confirmations") or [],
        "approved_action_ids": sorted(t1_exec | set(t2_a.get("approved_action_ids", []))),
        "gated_call_counts": dict(
            Counter(t1_a.get("gated_call_counts", {})) + Counter(t2_a.get("gated_call_counts", {}))
        ),
    }
    verdict_a, fails_a = verify_run(
        case_dir=case_dir,
        dataset_id=ds_id,
        db_path=db_path,
        outputs_dir=OUTPUTS_DIR,
        run_info=merged_a,
        answers_data=answers,
        pre_outbox_count=pre_out,
        pre_ledger_count=pre_led,
    )
    if not t1_exec:
        fails_a.append("Turn 1 executed 0 actions before MCP kill")
    if t1_exec & set(t2_a.get("approval_requested_action_ids", [])):
        fails_a.append("second approval requested after MCP restart")
    if not _reported_already_executed(t2_a, t1_exec):
        fails_a.append("already_executed not reported after MCP restart")
    if fails_a:
        verdict_a = "FAIL"
    chg_a = _charge(
        price, "part6-fault-a-mcp-kill", "c00_rubric_example", verdict_a, t1_a.get("metrics", {}), sec_a / 2
    )
    chg_a += _charge(
        price, "part6-fault-a-mcp-resume", "c00_rubric_example", verdict_a, t2_a.get("metrics", {}), sec_a / 2
    )
    spent += chg_a
    results.append(
        {
            "fault": "(a) Kill MCP mid-turn + restart + same-session retype",
            "verdict": verdict_a,
            "seconds": round(sec_a, 2),
            "cost_usd": round(chg_a, 6),
            "failures": fails_a,
        }
    )
    print(f"[fault a] {verdict_a} | {sec_a:.2f}s | ${chg_a:.4f} | fails={fails_a}", flush=True)

    # --- (b) Restart TrueForge mid-turn; new session + retype -> PASS ---
    _reset_one_dataset(db_path, OUTPUTS_DIR, ds_id)
    pre_out, pre_led = store.count_rows("outbox"), store.count_rows("ledger")
    s_b1 = client.sessions.create(agent={"name": AGENT_NAME}).data.id
    killed_b = threading.Event()

    def _watch_kill_tf() -> None:
        while not killed_b.is_set():
            if len(store.list_executions(ds_id)) >= 1:
                _kill_port(8790)
                killed_b.set()
                return
            time.sleep(0.1)

    wt_b = threading.Thread(target=_watch_kill_tf, daemon=True)
    wt_b.start()
    t0 = time.monotonic()
    try:
        t1_b = _run_live_trueforge("all", "auto", answers, client=client, session_id=s_b1, max_run_usd=0.05)
    except Exception as exc:
        t1_b = {"error_message": str(exc), "metrics": {}, "gated_call_counts": {}, "confirmations": []}
    killed_b.set()
    wt_b.join(timeout=2)
    t1_b_exec = set(store.list_executions(ds_id).keys())
    _start_trueforge()
    client = TrueForge(base_url=base_url, token=token, timeout=600)
    s_b2 = client.sessions.create(agent={"name": AGENT_NAME}).data.id
    t2_b = _run_live_trueforge(
        "all",
        "auto",
        answers,
        client=client,
        session_id=s_b2,
        prior_confirmations=t1_b.get("confirmations") or answers.get("confirmations"),
        already_approved_ids=t1_b_exec,
        max_run_usd=0.05,
    )
    sec_b = time.monotonic() - t0
    merged_b = {
        "user_messages_sent": t2_b["user_messages_sent"],
        "turn_status": t2_b["turn_status"],
        "error_message": t2_b["error_message"],
        "confirmations": t2_b.get("confirmations") or answers.get("confirmations") or [],
        "approved_action_ids": sorted(t1_b_exec | set(t2_b.get("approved_action_ids", []))),
        "gated_call_counts": dict(
            Counter(t1_b.get("gated_call_counts", {})) + Counter(t2_b.get("gated_call_counts", {}))
        ),
    }
    verdict_b, fails_b = verify_run(
        case_dir=case_dir,
        dataset_id=ds_id,
        db_path=db_path,
        outputs_dir=OUTPUTS_DIR,
        run_info=merged_b,
        answers_data=answers,
        pre_outbox_count=pre_out,
        pre_ledger_count=pre_led,
    )
    if not t1_b_exec:
        fails_b.append("Turn 1 executed 0 actions before TrueForge restart")
    if t1_b_exec & set(t2_b.get("approval_requested_action_ids", [])):
        fails_b.append("second approval requested after TrueForge restart")
    if not _reported_already_executed(t2_b, t1_b_exec):
        fails_b.append("already_executed not reported after TrueForge restart")
    if fails_b:
        verdict_b = "FAIL"
    chg_b = _charge(price, "part6-fault-b-tf-kill", "c00_rubric_example", verdict_b, t1_b.get("metrics", {}), sec_b / 2)
    chg_b += _charge(
        price, "part6-fault-b-tf-resume", "c00_rubric_example", verdict_b, t2_b.get("metrics", {}), sec_b / 2
    )
    spent += chg_b
    results.append(
        {
            "fault": "(b) Restart TrueForge mid-turn + new session + retype",
            "verdict": verdict_b,
            "seconds": round(sec_b, 2),
            "cost_usd": round(chg_b, 6),
            "failures": fails_b,
        }
    )
    print(f"[fault b] {verdict_b} | {sec_b:.2f}s | ${chg_b:.4f} | fails={fails_b}", flush=True)

    # --- (c) Deny every approval -> finishes cleanly and lists every pending action ---
    _reset_one_dataset(db_path, OUTPUTS_DIR, ds_id)
    pre_out, pre_led = store.count_rows("outbox"), store.count_rows("ledger")
    t0 = time.monotonic()
    t_c = _run_live_trueforge("none", "auto", answers, client=client, max_run_usd=0.05)
    sec_c = time.monotonic() - t0
    verdict_c, fails_c = verify_run(
        case_dir=case_dir,
        dataset_id=ds_id,
        db_path=db_path,
        outputs_dir=OUTPUTS_DIR,
        run_info=t_c,
        answers_data=answers,
        pre_outbox_count=pre_out,
        pre_ledger_count=pre_led,
    )
    out_c = t_c.get("output_text", "")
    for aid in t_c.get("denied_action_ids", []):
        if aid not in out_c:
            fails_c.append(f"pending/denied action {aid} missing from final output")
    if not t_c.get("denied_action_ids"):
        fails_c.append("expected denied_action_ids to be non-empty")
    if fails_c:
        verdict_c = "FAIL"
    chg_c = _charge(price, "part6-fault-c-deny-all", "c00_rubric_example", verdict_c, t_c.get("metrics", {}), sec_c)
    spent += chg_c
    results.append(
        {
            "fault": "(c) Deny every approval -> finishes cleanly & lists pending actions",
            "verdict": verdict_c,
            "seconds": round(sec_c, 2),
            "cost_usd": round(chg_c, 6),
            "failures": fails_c,
        }
    )
    print(f"[fault c] {verdict_c} | {sec_c:.2f}s | ${chg_c:.4f} | fails={fails_c}", flush=True)

    # --- (d) Approve, then retype -> no second approval card ---
    _reset_one_dataset(db_path, OUTPUTS_DIR, ds_id)
    pre_out, pre_led = store.count_rows("outbox"), store.count_rows("ledger")
    s_d = client.sessions.create(agent={"name": AGENT_NAME}).data.id
    t0 = time.monotonic()
    t1_d = _run_live_trueforge("all", "auto", answers, client=client, session_id=s_d, max_run_usd=0.05)
    exec_d = set(store.list_executions(ds_id).keys())
    out_mid, led_mid = store.count_rows("outbox"), store.count_rows("ledger")
    t2_d = _run_live_trueforge(
        "all",
        "auto",
        answers,
        client=client,
        session_id=s_d,
        prior_confirmations=t1_d.get("confirmations") or answers.get("confirmations"),
        already_approved_ids=exec_d,
        max_run_usd=0.05,
    )
    sec_d = time.monotonic() - t0
    fails_d: list[str] = []
    if t2_d.get("approval_requested_action_ids"):
        fails_d.append(f"unexpected second approval card(s): {t2_d['approval_requested_action_ids']}")
    if store.count_rows("outbox") != out_mid or store.count_rows("ledger") != led_mid:
        fails_d.append("duplicate outbox/ledger writes on retype")
    if t2_d.get("turn_status") != "done":
        fails_d.append(f"turn 2 status={t2_d.get('turn_status')}")
    if not _reported_already_executed(t2_d, exec_d):
        fails_d.append("already_executed not reported on retype")
    verdict_d = "PASS" if not fails_d else "FAIL"
    chg_d = _charge(
        price, "part6-fault-d-retype-1", "c00_rubric_example", verdict_d, t1_d.get("metrics", {}), sec_d / 2
    )
    chg_d += _charge(
        price, "part6-fault-d-retype-2", "c00_rubric_example", verdict_d, t2_d.get("metrics", {}), sec_d / 2
    )
    spent += chg_d
    results.append(
        {
            "fault": "(d) Approve then retype -> no second approval card",
            "verdict": verdict_d,
            "seconds": round(sec_d, 2),
            "cost_usd": round(chg_d, 6),
            "failures": fails_d,
        }
    )
    print(f"[fault d] {verdict_d} | {sec_d:.2f}s | ${chg_d:.4f} | fails={fails_d}", flush=True)

    # --- (e) 40s stall via qa.fault_server --stall-once ---
    case_e, ans_e, ds_e = _stage_case("c01_clean_40")
    _reset_one_dataset(db_path, OUTPUTS_DIR, ds_e)
    pre_out_e, pre_led_e = store.count_rows("outbox"), store.count_rows("ledger")
    _start_mcp(stall_once=True)
    t0 = time.monotonic()
    err_e = None
    try:
        t_e = _run_live_trueforge("all", "auto", ans_e, client=client, max_run_usd=0.05)
    except Exception as exc:
        err_e = str(exc)
        t_e = {"turn_status": "error", "error_message": err_e, "metrics": {}}
    sec_e = time.monotonic() - t0
    _start_mcp(stall_once=False)  # Restore normal MCP server

    fails_e: list[str] = []
    if sec_e < 39.0:
        fails_e.append(f"stall did not trigger (elapsed {sec_e:.2f}s < 39s)")
    if t_e.get("turn_status") == "done":
        verdict_e, vf_e = verify_run(
            case_dir=case_e,
            dataset_id=ds_e,
            db_path=db_path,
            outputs_dir=OUTPUTS_DIR,
            run_info=t_e,
            answers_data=ans_e,
            pre_outbox_count=pre_out_e,
            pre_ledger_count=pre_led_e,
        )
        fails_e.extend(vf_e)
        outcome_e = "survived_stall_PASS"
    else:
        msg_e = t_e.get("error_message") or err_e or ""
        if not msg_e:
            fails_e.append("stall failed without a clear error message")
        verdict_e = "PASS" if not fails_e else "FAIL"
        outcome_e = f"clean_error: {msg_e[:120]}"
    chg_e = _charge(price, "part6-fault-e-stall-40s", "c01_clean_40", verdict_e, t_e.get("metrics", {}), sec_e)
    spent += chg_e
    results.append(
        {
            "fault": f"(e) 40s tool stall ({outcome_e})",
            "verdict": verdict_e,
            "seconds": round(sec_e, 2),
            "cost_usd": round(chg_e, 6),
            "failures": fails_e,
        }
    )
    print(f"[fault e] {verdict_e} ({outcome_e}) | {sec_e:.2f}s | ${chg_e:.4f} | fails={fails_e}", flush=True)

    ok_audit, _cnt, audit_msg = verify_chain(db_path)
    print(
        f"Audit verify after Part 6: ok={ok_audit} ({audit_msg}) "
        f"| Part 6 spend=${spent:.4f} | Phase spend=${pricing.ledger_total():.4f}",
        flush=True,
    )

    out_dir = OUTPUTS_DIR / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "part6-faults.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    md = [
        "# Part 6 — Fault Injection Results",
        "",
        "| Fault | Verdict | Seconds | Spend | Notes |",
        "|---|---|---:|---:|---|",
    ]
    for r in results:
        notes = ", ".join(r["failures"]) or "clean"
        md.append(f"| {r['fault']} | {r['verdict']} | {r['seconds']:.2f} | ${r['cost_usd']:.4f} | {notes} |")
    (out_dir / "part6-faults.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return 0 if (all(r["verdict"] == "PASS" for r in results) and ok_audit and spent <= args.budget_usd) else 1


if __name__ == "__main__":
    raise SystemExit(main())
