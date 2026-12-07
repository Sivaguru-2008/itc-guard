"""Pre-flight verification for ITC Guard finale demo morning.

Prints PASS / FAIL for each of the 10 readiness checks:
  1. TrueForge server up
  2. ITC_MODEL answers a trivial turn
  3. MCP server up and registered
  4. Agent spec matches setup_agent (model, approvals by name, instructions sha256)
  5. NODE_OPTIONS has ipv4first
  6. Demo DB clean
  7. inputs/ empty (no leftover CSVs)
  8. Streamlit viewer up
  9. Audit verify OK
 10. Git working tree clean and HEAD tagged or tagged-ready
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.audit import verify_chain  # noqa: E402
from itc_guard.store import ITCStore  # noqa: E402
from scripts.run_case import INPUTS_DIR, OUTPUTS_DIR, load_dotenv  # noqa: E402
from scripts.setup_agent import (  # noqa: E402
    AGENT_NAME,
    GATED_TOOLS,
    INSTRUCTIONS_PATH,
    MCP_SERVER_NAME,
    find_exact_agent,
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
            return len(tools) == 8, f"{len(tools)} tools at {mcp_url}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ITC Guard finale preflight check.")
    parser.add_argument("--skip-llm", action="store_true", help="skip trivial turn check (offline/quota-safe)")
    args = parser.parse_args(argv)

    load_dotenv(REPO / ".env")
    base_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
    token = os.environ.get("TRUEFORGE_TOKEN", "").strip() or None
    itc_model = os.environ.get("ITC_MODEL", "").strip()
    mcp_url = os.environ.get("ITC_MCP_URL", "http://127.0.0.1:8765/mcp").strip()
    viewer_url = os.environ.get("ITC_VIEWER_URL", "http://localhost:8501").strip()
    db_path = Path(os.environ.get("ITC_DB_PATH", OUTPUTS_DIR / "itc.db"))

    results: list[tuple[str, bool, str]] = []

    # 1. TrueForge up
    tf_ok = False
    try:
        r = httpx.get(f"{base_url}/api/v1/agents", timeout=5)
        tf_ok = r.status_code == 200
        results.append(("TrueForge up", tf_ok, f"HTTP {r.status_code} at {base_url}"))
    except Exception as exc:
        results.append(("TrueForge up", False, f"{type(exc).__name__}: {exc}"))

    # 2. ITC_MODEL answers trivial turn
    if args.skip_llm:
        results.append(("ITC_MODEL trivial turn", True, f"SKIPPED (--skip-llm) [{itc_model}]"))
    elif not tf_ok:
        results.append(("ITC_MODEL trivial turn", False, "TrueForge is down"))
    else:
        try:
            from trueforge_sdk import TrueForge

            client = TrueForge(base_url=base_url, token=token, timeout=30)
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
            results.append(("ITC_MODEL trivial turn", ok, f"{itc_model} -> {turn_status} {turn_msg[:80]}".strip()))
        except Exception as exc:
            results.append(("ITC_MODEL trivial turn", False, f"{type(exc).__name__}: {exc}"))

    # 3. MCP server up and registered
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

            client = TrueForge(base_url=base_url, token=token, timeout=10)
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
    results.append(("MCP server up & registered", mcp_up and mcp_reg, f"{mcp_up_msg}; {mcp_reg_msg}"))

    # 4. Agent spec matches setup_agent (model, approvals by name, instructions hash)
    spec_ok = False
    spec_msg = "TrueForge unavailable"
    if tf_ok:
        try:
            from trueforge_sdk import TrueForge

            client = TrueForge(base_url=base_url, token=token, timeout=10)
            listed = client.agents.list(agent_name=AGENT_NAME)
            agents = listed.data if hasattr(listed, "data") else list(listed)
            agent = find_exact_agent(agents, AGENT_NAME)
            if agent is None:
                spec_msg = f"agent {AGENT_NAME!r} not found"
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
                    f"model={m_name}, approvals={approvals}, "
                    f"instr_sha={remote_hash} (local={local_hash}), iter={iter_lim}"
                )
        except Exception as exc:
            spec_msg = f"{type(exc).__name__}: {exc}"
    results.append(("Agent spec matches setup_agent", spec_ok, spec_msg))

    # 5. NODE_OPTIONS has ipv4first
    node_opts = os.environ.get("NODE_OPTIONS", "")
    start_ps1 = (REPO / "scripts" / "start_trueforge.ps1").read_text(encoding="utf-8")
    has_env_ipv4 = "ipv4first" in node_opts
    has_script_ipv4 = "ipv4first" in start_ps1
    results.append(
        (
            "NODE_OPTIONS has ipv4first",
            has_env_ipv4 or has_script_ipv4,
            f"env={'yes' if has_env_ipv4 else 'no'}, start_trueforge.ps1={'yes' if has_script_ipv4 else 'no'}",
        )
    )

    # 6. Demo DB clean
    if not db_path.exists():
        results.append(("Demo DB clean", True, f"no db yet at {db_path.name}"))
    else:
        try:
            st = ITCStore(db_path)
            counts = {t: st.count_rows(t) for t in ("datasets", "outbox", "ledger", "action_executions")}
            clean = all(v == 0 for v in counts.values())
            results.append(("Demo DB clean", clean, ", ".join(f"{k}={v}" for k, v in counts.items())))
        except Exception as exc:
            results.append(("Demo DB clean", False, f"{type(exc).__name__}: {exc}"))

    # 7. inputs/ empty
    csvs = sorted(p.name for p in INPUTS_DIR.glob("*.csv")) if INPUTS_DIR.exists() else []
    results.append(("inputs/ empty", len(csvs) == 0, "0 CSV files" if not csvs else f"found: {csvs}"))

    # 8. Viewer up
    try:
        vr = httpx.get(viewer_url, timeout=5)
        results.append(("Viewer up", vr.status_code == 200, f"HTTP {vr.status_code} at {viewer_url}"))
    except Exception as exc:
        results.append(("Viewer up", False, f"{type(exc).__name__}: {exc}"))

    # 9. Audit verify OK
    if not db_path.exists():
        results.append(("Audit verify OK", True, "no db yet (0 rows)"))
    else:
        ok_aud, aud_cnt, aud_msg = verify_chain(db_path)
        results.append(("Audit verify OK", ok_aud, f"{aud_msg} (rows={aud_cnt})"))

    # 10. Git working tree clean and HEAD tagged or tagged-ready
    st_proc = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True, text=True)
    head_proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True)
    tag_proc = subprocess.run(["git", "tag", "--points-at", "HEAD"], cwd=REPO, capture_output=True, text=True)
    dirty_lines = [ln for ln in st_proc.stdout.splitlines() if ln.strip()]
    tags = [t.strip() for t in tag_proc.stdout.splitlines() if t.strip()]
    git_clean = len(dirty_lines) == 0
    tag_note = f"tags={tags}" if tags else "tagged-ready (no tag yet)"
    results.append(
        (
            "Git clean & tagged-ready",
            git_clean,
            f"HEAD={head_proc.stdout.strip()} {tag_note}" + ("" if git_clean else f", dirty={len(dirty_lines)}"),
        )
    )

    all_ok = True
    for label, ok, detail in results:
        tag = "PASS" if ok else "FAIL"
        if not ok:
            all_ok = False
        print(f"{tag:4s} | {label:<30s} | {detail}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
