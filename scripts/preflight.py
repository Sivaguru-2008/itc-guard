"""Pre-flight verification for ITC Guard (demo morning & --local non-LLM mode).

Status tags:
  PASS — check executed and passed
  FAIL — check executed and failed (exit code 1)
  SKIP — check intentionally skipped or live optional daemon not running in --local mode (never reported as PASS)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.audit import verify_chain  # noqa: E402
from itc_guard.server import create_server  # noqa: E402
from itc_guard.store import ITCStore  # noqa: E402
from scripts.run_case import INPUTS_DIR, OUTPUTS_DIR, load_dotenv  # noqa: E402
from scripts.setup_agent import (  # noqa: E402
    AGENT_NAME,
    ALLOWED_MCP_TOOLS,
    EXPECTED_ENABLED_TOOLS,
    GATED_TOOLS,
    INSTRUCTIONS_PATH,
    MCP_SERVER_NAME,
    find_exact_agent,
    validate_static_config,
)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


async def _check_mcp_live(mcp_url: str) -> tuple[bool, str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async with streamable_http_client(mcp_url) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            return len(tools) == len(ALLOWED_MCP_TOOLS), f"{len(tools)} tools at {mcp_url}"


def _check_inprocess_mcp_contract() -> tuple[bool, str]:
    expected = {
        "load_month": (False, False, True),
        "reconcile": (False, False, True),
        "list_actions": (True, False, True),
        "list_items": (True, False, True),
        "explain_item": (True, False, True),
        "rank_suppliers": (True, False, True),
        "verify_outcome": (True, False, True),
        "verify_audit": (True, False, True),
        "export_report": (False, False, True),
        "send_vendor_email": (False, True, True),
        "post_journal_entry": (False, True, True),
    }
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        mcp, _ = create_server(inputs_dir=tmp / "in", outputs_dir=tmp / "out", db_path=tmp / "out" / "itc.db")
        tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    if set(tools) != set(expected):
        return False, f"tool set mismatch: {sorted(tools)}"
    for name, (ro, dest, idem) in expected.items():
        ann = tools[name].annotations
        if ann is None:
            return False, f"missing ToolAnnotations on {name}"
        if (ann.read_only_hint, ann.destructive_hint, ann.idempotent_hint) != (ro, dest, idem):
            return (
                False,
                f"annotation mismatch on {name}: {(ann.read_only_hint, ann.destructive_hint, ann.idempotent_hint)}",
            )
    return True, f"{len(expected)} tools verified in-process with matching ToolAnnotations"


PIN_DIR = REPO / "tools" / "trueforge"
GATEWAY_LATENCY_MAX_S = 20.0
LANES = ("judge_a", "judge_b")


def pinned_trueforge_version() -> str:
    """Exact version tools/trueforge pins (package.json dependency, no range)."""
    pkg = json.loads((PIN_DIR / "package.json").read_text(encoding="utf-8"))
    return pkg["dependencies"]["@truefoundry/trueforge"]


def _attr_or_key(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def check_agent_tool_allowlist(agent: Any) -> tuple[bool, str]:
    """Verify the saved TrueForge agent's enabled tools match EXPECTED_ENABLED_TOOLS exactly."""
    man = _attr_or_key(agent, "manifest")
    servers = list(_attr_or_key(man, "mcp_servers", []) or [])
    if len(servers) != 1:
        return False, f"expected 1 MCP server ({MCP_SERVER_NAME}), found {len(servers)}"
    srv = servers[0]
    if _attr_or_key(srv, "name") != MCP_SERVER_NAME:
        return False, f"unexpected MCP server {_attr_or_key(srv, 'name')!r}"
    enable_tools = list(_attr_or_key(srv, "enable_tools", []) or [])
    disable_tools = list(_attr_or_key(srv, "disable_tools", []) or [])
    if disable_tools:
        return False, f"unexpected disable_tools={disable_tools}"
    if enable_tools != list(ALLOWED_MCP_TOOLS):
        return False, f"mcp enable_tools={enable_tools} != allowlist {list(ALLOWED_MCP_TOOLS)}"

    cfg = _attr_or_key(man, "config")
    enabled_builtins: list[str] = []
    if _attr_or_key(_attr_or_key(cfg, "ask_user_questions"), "enabled", True):
        enabled_builtins.append("ask_user_question")
    if _attr_or_key(_attr_or_key(cfg, "generative_ui"), "enabled", True):
        enabled_builtins.append("get_openui_instructions")
    # Unconditional in TrueForge builtinsFromSpec.ts:33 (no RuntimeConfigSchema flag to disable).
    enabled_builtins.append("get_current_datetime")
    if _attr_or_key(_attr_or_key(cfg, "web_search"), "enabled", False):
        enabled_builtins.extend(["web_search", "web_fetch"])
    if _attr_or_key(_attr_or_key(cfg, "memory"), "enabled", False):
        enabled_builtins.extend(["memory_search", "memory_add"])
    if _attr_or_key(_attr_or_key(cfg, "sandbox"), "enabled", False):
        enabled_builtins.extend(["sandbox_exec", "sandbox_files"])
    if _attr_or_key(_attr_or_key(cfg, "dynamic_sub_agents"), "enabled", True):
        enabled_builtins.extend(["task", "list_subagents"])
    if _attr_or_key(_attr_or_key(cfg, "artifacts"), "enabled", False):
        enabled_builtins.extend(["push_artifact", "pull_artifact", "list_artifacts"])

    derived = [*enable_tools, *enabled_builtins]
    if set(derived) != set(EXPECTED_ENABLED_TOOLS) or len(derived) != len(EXPECTED_ENABLED_TOOLS):
        extra = sorted(set(derived) - set(EXPECTED_ENABLED_TOOLS))
        missing = sorted(set(EXPECTED_ENABLED_TOOLS) - set(derived))
        return False, f"allowlist mismatch (extra={extra}, missing={missing})"
    return True, f"{len(derived)} tools match allowlist: {', '.join(derived)}"


RESILIENCE_PRELOAD = REPO / "scripts" / "trueforge_resilience.cjs"


def running_trueforge_cmdlines() -> list[str] | None:
    """Command lines of running node processes that run TrueForge's dist/cli.js; None if they cannot be read."""
    try:
        if sys.platform == "win32":
            cmd = [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | ForEach-Object { $_.CommandLine }",
            ]
        else:
            cmd = ["ps", "-eo", "args"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [ln for ln in out.splitlines() if "trueforge" in ln.lower() and "cli.js" in ln]


def _add(results: list[dict[str, str]], name: str, status: str, detail: str) -> None:
    if status not in ("PASS", "FAIL", "SKIP"):
        raise ValueError(f"invalid status {status!r}")
    results.append({"name": name, "status": status, "detail": detail})


def run_preflight(argv: list[str] | None = None) -> tuple[int, dict[str, Any]]:
    parser = argparse.ArgumentParser(description="ITC Guard finale preflight check.")
    parser.add_argument(
        "--local", action="store_true", help="non-LLM mode checking config, local DB/audit, and reachable services"
    )
    parser.add_argument(
        "--skip-llm", action="store_true", help="skip trivial LLM turn check (reports SKIP, never PASS)"
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="print JSON output (no secrets)")
    parser.add_argument("--env-file", type=Path, default=REPO / ".env")
    parser.add_argument("--db", type=Path, default=None, help="override SQLite DB path for local check")
    parser.add_argument("--inputs-dir", type=Path, default=None, help="override inputs/ dir for local check")
    parser.add_argument(
        "--require-clean-git", action="store_true", help="fail if git tree is dirty even in --local mode"
    )
    parser.add_argument(
        "--keep-state",
        action="store_true",
        help="mid-demo restart (make.ps1 demo-start -NoReset): report 'Demo DB clean' and 'inputs/ empty' as SKIP",
    )
    args = parser.parse_args(argv)

    local_mode = args.local
    skip_llm = args.skip_llm or local_mode

    load_dotenv(args.env_file)
    base_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
    token = os.environ.get("TRUEFORGE_TOKEN", "").strip() or None
    itc_model = os.environ.get("ITC_MODEL", "").strip()
    mcp_url = os.environ.get("ITC_MCP_URL", "http://127.0.0.1:8765/mcp").strip()
    viewer_url = os.environ.get("ITC_VIEWER_URL", "http://localhost:8501").strip()
    db_path = args.db if args.db is not None else Path(os.environ.get("ITC_DB_PATH", OUTPUTS_DIR / "itc.db"))
    inputs_dir = args.inputs_dir if args.inputs_dir is not None else INPUTS_DIR

    results: list[dict[str, str]] = []

    # 0. Static configuration & environment check (never prints secrets/tokens)
    try:
        validate_static_config(
            base_url=base_url,
            mcp_url=mcp_url,
            model_name=itc_model,
            instructions_path=INSTRUCTIONS_PATH,
        )
        token_state = "set" if token else "empty(local)"
        instr_sha = _sha256_text(INSTRUCTIONS_PATH.read_text(encoding="utf-8"))
        _add(
            results,
            "Static config & env",
            "PASS",
            f"base={base_url}, mcp={mcp_url}, model={itc_model}, token={token_state}, instr_sha={instr_sha}",
        )
    except Exception as exc:
        _add(results, "Static config & env", "FAIL", f"{type(exc).__name__}: {exc}")

    # 0b. In-process MCP contract check
    contract_ok, contract_msg = _check_inprocess_mcp_contract()
    _add(results, "MCP contract (in-process)", "PASS" if contract_ok else "FAIL", contract_msg)

    # 1. TrueForge server up (required in demo mode; optional-SKIP if down in --local)
    tf_ok = False
    try:
        r = httpx.get(f"{base_url}/api/v1/agents", timeout=3)
        tf_ok = r.status_code == 200
        _add(results, "TrueForge up", "PASS" if tf_ok else "FAIL", f"HTTP {r.status_code} at {base_url}")
    except Exception as exc:
        _add(
            results,
            "TrueForge up",
            "SKIP" if local_mode else "FAIL",
            f"{'NOT RUNNING (--local): ' if local_mode else ''}{type(exc).__name__}: {exc}",
        )

    # 1b. Running TrueForge is the pinned version (GET /healthz -> {"status","version"}; dist/main.js)
    try:
        want = pinned_trueforge_version()
    except Exception as exc:
        want = ""
        _add(results, "TrueForge version pinned", "FAIL", f"tools/trueforge/package.json: {type(exc).__name__}")
    if want:
        if not tf_ok:
            _add(
                results,
                "TrueForge version pinned",
                "SKIP" if local_mode else "FAIL",
                f"pinned {want}; TrueForge not running",
            )
        else:
            try:
                running = httpx.get(f"{base_url}/healthz", timeout=3).json().get("version")
            except Exception as exc:
                running = f"unreadable ({type(exc).__name__})"
            _add(
                results,
                "TrueForge version pinned",
                "PASS" if running == want else "FAIL",
                f"running {running}, pinned {want} (tools/trueforge)",
            )

    # 2. ITC_MODEL answers trivial turn (NEVER reported as PASS when skipped)
    turn_seconds: float | None = None
    if skip_llm:
        reason = "NOT TESTED (--local mode; no LLM calls)" if local_mode else "NOT TESTED (--skip-llm)"
        _add(results, "ITC_MODEL trivial turn", "SKIP", f"{reason} [model={itc_model or 'unset'}]")
    elif not tf_ok:
        _add(results, "ITC_MODEL trivial turn", "FAIL", "TrueForge is down")
    else:
        try:
            from trueforge_sdk import TrueForge

            client = TrueForge(base_url=base_url, token=token, timeout=30)
            t0 = time.monotonic()
            s = client.sessions.create(agent={"name": AGENT_NAME}).data.id
            turn_status = "unknown"
            turn_msg = ""
            for w in client.sessions.create_turn_stream(
                session_id=s, input=[{"type": "user.message", "content": "Reply OK."}]
            ).with_metadata():
                ev = w.data
                if ev.type == "turn.done":
                    turn_status = ev.state.status
                    turn_msg = getattr(ev.state, "message", None) or ""
                    break
            ok = turn_status == "done"
            turn_seconds = round(time.monotonic() - t0, 2) if ok else None
            _add(
                results,
                "ITC_MODEL trivial turn",
                "PASS" if ok else "FAIL",
                f"{itc_model} -> {turn_status} {turn_msg[:80]}".strip(),
            )
        except Exception as exc:
            _add(results, "ITC_MODEL trivial turn", "FAIL", f"{type(exc).__name__}: {exc}")

    # 2b. Gateway latency: the trivial turn goes TrueForge -> gateway -> model and back.
    if skip_llm:
        _add(results, "Gateway latency OK", "SKIP", "NOT TESTED (no LLM turn)")
    elif turn_seconds is None:
        _add(results, "Gateway latency OK", "FAIL", "no completed trivial turn to time")
    else:
        _add(
            results,
            "Gateway latency OK",
            "PASS" if turn_seconds <= GATEWAY_LATENCY_MAX_S else "FAIL",
            f"trivial turn {turn_seconds:.2f}s (limit {GATEWAY_LATENCY_MAX_S:.0f}s)",
        )

    # 3. MCP server live up & registered
    mcp_up = False
    mcp_up_msg = ""
    try:
        mcp_up, mcp_up_msg = asyncio.run(_check_mcp_live(mcp_url))
    except Exception as exc:
        mcp_up_msg = f"{type(exc).__name__}: {exc}"

    mcp_reg = False
    mcp_reg_msg = "TrueForge unavailable"
    if tf_ok:
        try:
            from trueforge_sdk import TrueForge

            client = TrueForge(base_url=base_url, token=token, timeout=5)
            listed = client.settings.mcp_servers.list()
            servers = listed.data if hasattr(listed, "data") else list(listed)
            match = next(
                (s for s in servers if getattr(getattr(s, "manifest", None), "name", None) == MCP_SERVER_NAME),
                None,
            )
            if match is not None:
                reg_url = getattr(getattr(match, "manifest", None), "url", None)
                mcp_reg = reg_url == mcp_url
                mcp_reg_msg = f"registered={reg_url}"
            else:
                mcp_reg_msg = "not registered in TrueForge"
        except Exception as exc:
            mcp_reg_msg = f"{type(exc).__name__}: {exc}"

    if local_mode and not mcp_up and not tf_ok:
        _add(results, "MCP server up & registered", "SKIP", f"live daemon stopped (--local): {mcp_up_msg}")
    elif local_mode and not mcp_up and tf_ok:
        # TrueForge is up so registration can still be verified, live daemon is down -> SKIP live transport, check reg
        _add(
            results,
            "MCP server up & registered",
            "SKIP" if mcp_reg else "FAIL",
            f"live daemon stopped (--local); {mcp_reg_msg}",
        )
    elif local_mode and mcp_up and not tf_ok:
        _add(results, "MCP server up & registered", "PASS", f"{mcp_up_msg}; TrueForge stopped (--local)")
    else:
        _add(
            results,
            "MCP server up & registered",
            "PASS" if (mcp_up and mcp_reg) else "FAIL",
            f"{mcp_up_msg}; {mcp_reg_msg}",
        )

    # 4. Agent spec matches setup_agent (always enforced when TrueForge is reachable!)
    if not tf_ok:
        _add(
            results,
            "Agent spec matches setup_agent",
            "SKIP" if local_mode else "FAIL",
            "TrueForge unreachable" + (" (--local)" if local_mode else ""),
        )
        _add(
            results,
            "Agent enabled tools allowlist",
            "SKIP" if local_mode else "FAIL",
            "TrueForge unreachable" + (" (--local)" if local_mode else ""),
        )
    else:
        try:
            from trueforge_sdk import TrueForge

            client = TrueForge(base_url=base_url, token=token, timeout=5)
            listed = client.agents.list(agent_name=AGENT_NAME)
            agents = listed.data if hasattr(listed, "data") else list(listed)
            agent = find_exact_agent(agents, AGENT_NAME)
            if agent is None:
                _add(results, "Agent spec matches setup_agent", "FAIL", f"agent {AGENT_NAME!r} not found")
            else:
                man = agent.manifest if hasattr(agent, "manifest") else agent["manifest"]
                m_name = getattr(getattr(man, "model", None), "name", None)
                srv = next(
                    (
                        s
                        for s in (getattr(man, "mcp_servers", None) or [])
                        if getattr(s, "name", None) == MCP_SERVER_NAME
                    ),
                    None,
                )
                approvals = list(getattr(srv, "require_approval_for_tools", None) or []) if srv else []
                remote_hash = _sha256_text(getattr(man, "instructions", "") or "")
                local_hash = _sha256_text(INSTRUCTIONS_PATH.read_text(encoding="utf-8"))
                cfg = getattr(man, "config", None)
                iter_lim = getattr(cfg, "iteration_limit", None)
                spec_ok = (
                    m_name == itc_model
                    and sorted(approvals) == sorted(GATED_TOOLS)
                    and remote_hash == local_hash
                    and iter_lim == 30
                )
                spec_msg = (
                    f"model={m_name} (expected={itc_model}), approvals={approvals}, "
                    f"instr_sha={remote_hash} (local={local_hash}), iter={iter_lim}"
                )
                _add(results, "Agent spec matches setup_agent", "PASS" if spec_ok else "FAIL", spec_msg)
                allow_ok, allow_msg = check_agent_tool_allowlist(agent)
                _add(results, "Agent enabled tools allowlist", "PASS" if allow_ok else "FAIL", allow_msg)
        except Exception as exc:
            _add(results, "Agent spec matches setup_agent", "FAIL", f"{type(exc).__name__}: {exc}")
            _add(results, "Agent enabled tools allowlist", "FAIL", f"{type(exc).__name__}: {exc}")

    # 5. TrueForge launcher flags (OUTBOUND_URL_ALLOWED_HOSTS + ipv4first)
    node_opts = os.environ.get("NODE_OPTIONS", "")
    start_ps1 = (REPO / "scripts" / "start_trueforge.ps1").read_text(encoding="utf-8")
    has_env_ipv4 = "ipv4first" in node_opts
    has_script_ipv4 = "ipv4first" in start_ps1
    has_allowlist = "OUTBOUND_URL_ALLOWED_HOSTS" in start_ps1 and "127.0.0.1" in start_ps1
    code_lines = [ln for ln in start_ps1.splitlines() if not ln.lstrip().startswith("#")]
    uses_npx = any("npx" in ln for ln in code_lines)
    # Model connect timeout/retries raised so a short gateway blip does not end the turn (Phase 8, c13).
    has_retry = "MODEL_HTTP_CONNECT_TIMEOUT_MS" in start_ps1 and "MODEL_HTTP_MAX_RETRIES" in start_ps1
    # DNS + dropped-connection retries (scripts/trueforge_resilience.cjs, preloaded with node -r).
    has_preload = RESILIENCE_PRELOAD.name in start_ps1 and RESILIENCE_PRELOAD.is_file()
    launcher_ok = (has_env_ipv4 or has_script_ipv4) and has_allowlist and has_retry and has_preload and not uses_npx
    launcher_detail = (
        f"env_ipv4={'yes' if has_env_ipv4 else 'no'}, "
        f"script_ipv4={'yes' if has_script_ipv4 else 'no'}, "
        f"allowlist={'yes' if has_allowlist else 'no'}, "
        f"model_retry={'yes' if has_retry else 'no'}, "
        f"net_retry_preload={'yes' if has_preload else 'no'}, "
        f"npx={'yes' if uses_npx else 'no'}"
    )
    _add(
        results,
        "Launcher node+ipv4first, no npx",
        "PASS" if launcher_ok else "FAIL",
        launcher_detail,
    )

    # 5b. The TrueForge that is running now was started with the preload (one started before it has no retries).
    if not tf_ok:
        _add(results, "TrueForge network retries loaded", "SKIP", "NOT CHECKED (TrueForge not running)")
    else:
        cmdlines = running_trueforge_cmdlines()
        if cmdlines is None:
            _add(results, "TrueForge network retries loaded", "SKIP", "NOT CHECKED (process list unreadable)")
        else:
            loaded = any(RESILIENCE_PRELOAD.name in c for c in cmdlines)
            _add(
                results,
                "TrueForge network retries loaded",
                "PASS" if loaded else "FAIL",
                f"{len(cmdlines)} TrueForge process(es); preload {'present' if loaded else 'MISSING'}"
                + ("" if loaded else ": restart TrueForge with .\\make.ps1 demo-start (it runs start_trueforge.ps1)"),
            )

    # 6. Local DB clean
    if args.keep_state:
        _add(results, "Demo DB clean", "SKIP", "state kept on purpose (--keep-state); not checked")
    elif not db_path.exists():
        _add(results, "Demo DB clean", "FAIL", f"no db at {db_path.name}: run .\\make.ps1 demo-reset")
    else:
        try:
            st = ITCStore(db_path)
            counts = {t: st.count_rows(t) for t in ("datasets", "outbox", "ledger", "action_executions")}
            clean = all(v == 0 for v in counts.values())
            detail = ", ".join(f"{k}={v}" for k, v in counts.items())
            _add(
                results, "Demo DB clean", "PASS" if clean else "FAIL", detail.replace("action_executions", "executions")
            )
        except Exception as exc:
            _add(results, "Demo DB clean", "FAIL", f"{type(exc).__name__}: {exc}")

    # 7. inputs/ empty: no loose CSV/XLSX, and judge_a + judge_b exist and are empty
    loose = sorted(p.name for pat in ("*.csv", "*.xlsx") for p in inputs_dir.glob(pat)) if inputs_dir.exists() else []
    lane_state = {}
    for lane in LANES:
        folder = inputs_dir / lane
        lane_state[lane] = len(list(folder.iterdir())) if folder.is_dir() else -1
    inputs_ok = not loose and all(n == 0 for n in lane_state.values())
    _add(
        results,
        "inputs/ empty",
        "SKIP" if args.keep_state else "PASS" if inputs_ok else "FAIL",
        ", ".join(f"{k}={'missing' if n < 0 else f'{n} entries'}" for k, n in lane_state.items())
        + (f"; loose files: {loose}" if loose else "; 0 loose files"),
    )

    # 8. Viewer up
    try:
        vr = httpx.get(viewer_url, timeout=3)
        _add(
            results, "Viewer up", "PASS" if vr.status_code == 200 else "FAIL", f"HTTP {vr.status_code} at {viewer_url}"
        )
    except Exception as exc:
        _add(
            results,
            "Viewer up",
            "SKIP" if local_mode else "FAIL",
            f"{'NOT RUNNING (--local): ' if local_mode else ''}{type(exc).__name__}: {exc}",
        )

    # 9. Audit verify OK
    if not db_path.exists():
        _add(results, "Audit verify OK", "FAIL", "no db: run .\\make.ps1 demo-reset")
    else:
        ok_aud, aud_cnt, aud_msg = verify_chain(db_path)
        _add(results, "Audit verify OK", "PASS" if ok_aud else "FAIL", f"{aud_msg} (rows={aud_cnt})")

    # 10. Git working tree status
    st_proc = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True, text=True)
    head_proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True)
    tag_proc = subprocess.run(["git", "tag", "--points-at", "HEAD"], cwd=REPO, capture_output=True, text=True)
    dirty_lines = [ln for ln in st_proc.stdout.splitlines() if ln.strip()]
    tags = [t.strip() for t in tag_proc.stdout.splitlines() if t.strip()]
    git_clean = len(dirty_lines) == 0
    tag_note = f"tags={tags}" if tags else "tagged-ready (no tag yet)"
    if git_clean:
        git_status = "PASS"
    elif local_mode and not args.require_clean_git:
        git_status = "SKIP"
    else:
        git_status = "FAIL"
    _add(
        results,
        "Git clean & tagged-ready",
        git_status,
        f"HEAD={head_proc.stdout.strip()} {tag_note}" + ("" if git_clean else f", dirty={len(dirty_lines)}"),
    )

    counts = {s: sum(1 for item in results if item["status"] == s) for s in ("PASS", "FAIL", "SKIP")}
    overall_ok = counts["FAIL"] == 0
    payload = {
        "mode": "local" if local_mode else ("skip-llm" if skip_llm else "full"),
        "overall_ok": overall_ok,
        "counts": counts,
        "checks": results,
    }
    return (0 if overall_ok else 1), payload


def main(argv: list[str] | None = None) -> int:
    code, payload = run_preflight(argv)
    if "--json" in (argv if argv is not None else sys.argv[1:]):
        print(json.dumps(payload, indent=2))
    else:
        for item in payload["checks"]:
            print(f"{item['status']:4s} | {item['name']:<32s} | {item['detail']}")
    return code


if __name__ == "__main__":
    sys.exit(main())
