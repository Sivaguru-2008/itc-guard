"""End-to-end case runner for ITC Guard (live TrueForge agent OR --dry-run direct MCP).

Usage:
  python scripts/run_case.py --case c00_rubric_example --approve all --answers auto
  python scripts/run_case.py --case c00_rubric_example --approve all --answers auto --dry-run

APIs cited:
- TrueForge sessions/streaming/approvals/questions: docs/PLATFORM_NOTES.md sections 4-8
  (refs/trueforge/docs/api/use-agent.mdx)
- MCP streamable HTTP client: .venv/Lib/site-packages/mcp/client/streamable_http.py (mcp 2.3.0)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from itc_guard.audit import verify_chain  # noqa: E402
from itc_guard.engine import run as engine_run  # noqa: E402
from itc_guard.store import ITCStore, dataset_id_for_bytes  # noqa: E402
from scripts.secrets_guard import redact, redact_obj  # noqa: E402

CASES_DIR = REPO / "cases"
INPUTS_DIR = REPO / "inputs"
OUTPUTS_DIR = REPO / "outputs"
STANDARD_INSTRUCTION_PATH = REPO / "agent" / "standard_instruction.txt"
AGENT_NAME = "itc-guard"
GATED_TOOLS = frozenset({"send_vendor_email", "post_journal_entry"})
TOLERANCE = Decimal("1.00")

# TrueForge resets iteration_limit on every pause (docs/PLATFORM_NOTES.md gotcha 1).
MAX_PAUSES_PER_TURN = 40
RATE_LIMIT_MAX_TRIES = 4
RATE_LIMIT_BASE_WAIT_S = 10.0


def is_rate_limit_error(message: str | None) -> bool:
    """Detect provider rate-limit errors (HTTP 429 or 'rate limit' text)."""
    if not message:
        return False
    low = message.lower()
    return "rate limit" in low or "rate_limit" in low or "too many requests" in low or bool(re.search(r"\b429\b", low))


def is_daily_quota_error(message: str | None) -> bool:
    """Detect daily quota exhaustion (retry waits measured in hours or RPD limits)."""
    if not message:
        return False
    low = message.lower()
    return "per day" in low or bool(re.search(r"(?:try again|retry)\s+in\s+\d+\s*h", low))


def parse_retry_after_seconds(message: str | None) -> float | None:
    """Extract wait duration from retry-after / 'try again in ...s' / 'retry in ...s' text, adding a 1s buffer."""
    if not message:
        return None
    m = re.search(r"(?:try again|retry)\s+in\s*(?:(\d+)\s*m)?\s*(\d+(?:\.\d+)?)\s*s", message, re.IGNORECASE)
    if m:
        mins = int(m.group(1) or 0)
        secs = float(m.group(2))
        return max(5.0, mins * 60.0 + secs + 1.0)
    m2 = re.search(r"retry[-_\s]?after[:=\s]+(\d+(?:\.\d+)?)\s*s?", message, re.IGNORECASE)
    if m2:
        return max(5.0, float(m2.group(1)) + 1.0)
    return None


def _match_question_item_id(question: str, answers_map: dict[str, str]) -> str | None:
    """Match an ask_user_question prompt to its PR-<row> item id without PR-40/PR-407 substring collisions."""
    for iid in sorted(answers_map, key=len, reverse=True):
        if re.search(rf"\b{re.escape(iid)}\b", question):
            return iid
    m = re.search(r"\b(PR-\d+)\b", question)
    if m:
        return m.group(1)
    # Fallback when model quotes books_ref like purchase_register.csv:17 instead of PR-17
    m_ref = re.search(r"purchase_register\.csv:(\d+)\b", question, re.IGNORECASE)
    if m_ref:
        return f"PR-{m_ref.group(1)}"
    return None


def services_up(base_url: str, mcp_url: str) -> str | None:
    """Return None when TrueForge /healthz answers and the MCP port accepts a connection, else why not.

    Phase 8: live batteries stop on a dead service instead of booking failed runs. /healthz is the
    TrueForge health route (dist/main.js, app.get("/healthz")).
    """
    import urllib.parse
    import urllib.request

    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/healthz", timeout=5) as resp:
            if resp.status != 200:
                return f"TrueForge /healthz returned {resp.status}"
    except OSError as exc:
        return f"TrueForge not answering at {base_url} ({type(exc).__name__})"
    parts = urllib.parse.urlsplit(mcp_url)
    try:
        with socket.create_connection((parts.hostname or "127.0.0.1", parts.port or 80), timeout=3):
            pass
    except OSError as exc:
        return f"MCP server not reachable at {mcp_url} ({type(exc).__name__})"
    return None


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.25):
            return True
    except OSError:
        return False


def _start_ephemeral_mcp(inputs_dir: Path, outputs_dir: Path, db_path: Path):
    """Start the real ITC Guard MCP server on a free local port in a background thread."""
    import uvicorn

    from itc_guard.server import create_server

    mcp, _store = create_server(inputs_dir=inputs_dir, outputs_dir=outputs_dir, db_path=db_path)
    app = mcp.streamable_http_app(streamable_http_path="/mcp", host="127.0.0.1")
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if _port_open("127.0.0.1", port):
            return f"http://127.0.0.1:{port}/mcp", server, thread
        time.sleep(0.05)
    raise RuntimeError("ephemeral MCP server did not start")


def _load_answers(case_dir: Path, filename: str = "answers.json") -> dict[str, Any]:
    path = case_dir / filename
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _answer_for_item(
    item_id: str,
    options: list[str],
    answers_map: dict[str, str],
    mode: str,
) -> str:
    """Return the user's choice for a needs_user item (candidate ref or 'none')."""
    if mode == "auto":
        return answers_map.get(item_id, "none")
    print(f"\n[ask] {item_id} — choose one of: {options}")
    choice = input("Your choice (exact ref or 'none'): ").strip()
    if choice.lower() in ("none", "none of these", ""):
        return "none"
    return choice


def _approve_decision(mode: str, approved_so_far: int) -> bool:
    if mode == "all":
        return True
    if mode == "none":
        return False
    if mode == "first":
        return approved_so_far == 0
    return False


# ---------------------------------------------------------------- --dry-run (direct MCP client)


async def _dry_run_mcp(
    url: str,
    approve_mode: str,
    answers_mode: str,
    answers_data: dict[str, Any],
) -> dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    answers_map = {c["item_id"]: c["choice"] for c in answers_data.get("confirmations", [])}
    tool_calls: list[dict[str, Any]] = []
    gated_call_counts: Counter[str] = Counter()
    approved_action_ids: list[str] = []
    denied_action_ids: list[str] = []
    confirmations: list[dict[str, str]] = []
    dataset_id: str | None = None
    stopped: dict[str, Any] | None = None
    final_reconcile: dict[str, Any] | None = None
    export_res: dict[str, Any] | None = None

    async with streamable_http_client(url) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()

            async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
                res = await session.call_tool(name, args)
                data = res.structured_content
                assert isinstance(data, dict), f"tool {name} returned non-dict structured_content"
                tool_calls.append({"tool": name, "args": args, "status": data.get("status")})
                return data

            # 1. load_month
            loaded = await call("load_month", {"register_file": "purchase_register.csv", "gstr2b_file": "gstr2b.csv"})
            if loaded.get("status") == "stopped":
                stopped = loaded.get("stop")
                return {
                    "dataset_id": None,
                    "stopped": stopped,
                    "tool_calls": tool_calls,
                    "gated_call_counts": dict(gated_call_counts),
                    "approved_action_ids": approved_action_ids,
                    "denied_action_ids": denied_action_ids,
                    "confirmations": confirmations,
                    "final_reconcile": None,
                    "export": None,
                }
            if loaded.get("status") != "ok":
                raise RuntimeError(f"load_month failed: {loaded}")
            dataset_id = loaded["dataset_id"]

            # 2. reconcile
            rec = await call("reconcile", {"dataset_id": dataset_id})
            final_reconcile = rec

            # 3. confirm needs_user (if any) and re-reconcile
            needs = rec.get("needs_user", [])
            if needs:
                for n in needs:
                    choice = _answer_for_item(n["item_id"], n["candidate_options"], answers_map, answers_mode)
                    confirmations.append({"item_id": n["item_id"], "choice": choice})
                rec = await call("reconcile", {"dataset_id": dataset_id, "confirmations": confirmations})
                final_reconcile = rec

            # 4. proposed actions (page via list_actions if has_more, each at most once, obeying --approve)
            all_actions = list(rec.get("proposed_actions", []))
            if rec.get("proposed_actions_has_more"):
                page = 2
                while True:
                    paged = await call(
                        "list_actions", {"dataset_id": dataset_id, "page": page, "confirmations": confirmations}
                    )
                    all_actions.extend(paged.get("proposed_actions", []))
                    if not paged.get("has_more"):
                        break
                    page += 1

            for act in all_actions:
                aid = act["action_id"]
                if not _approve_decision(approve_mode, len(approved_action_ids)):
                    denied_action_ids.append(aid)
                    continue
                approved_action_ids.append(aid)
                gated_call_counts[aid] += 1
                if act["kind"] == "vendor_email":
                    await call(
                        "send_vendor_email",
                        {
                            "dataset_id": dataset_id,
                            "action_id": aid,
                            "gstin": act["gstin"],
                            "item_ids": act["item_ids"],
                            "amount_at_risk": act["amount_at_risk"],
                        },
                    )
                elif act["kind"] == "reversal_entry":
                    await call(
                        "post_journal_entry",
                        {
                            "dataset_id": dataset_id,
                            "action_id": aid,
                            "item_ids": act["item_ids"],
                            "amount": act["amount_at_risk"],
                        },
                    )

            # 5. export_report
            export_res = await call("export_report", {"dataset_id": dataset_id, "confirmations": confirmations})

    return {
        "dataset_id": dataset_id,
        "stopped": stopped,
        "tool_calls": tool_calls,
        "gated_call_counts": dict(gated_call_counts),
        "approved_action_ids": approved_action_ids,
        "denied_action_ids": denied_action_ids,
        "confirmations": confirmations,
        "final_reconcile": final_reconcile,
        "export": export_res,
    }


# ---------------------------------------------------------------- live TrueForge mode


def _mcp_target(call: Any) -> tuple[str | None, str]:
    """docs/PLATFORM_NOTES.md section 6."""
    info = call.tool_info
    if info.type == "mcp":
        return info.server_name, info.name
    if info.name == "call_tool":
        args = json.loads(call.function.arguments or "{}")
        return args.get("mcp_server"), args.get("tool_name", "call_tool")
    return None, info.name


def _run_live_trueforge(
    approve_mode: str,
    answers_mode: str,
    answers_data: dict[str, Any],
    *,
    client: Any | None = None,
    session_id: str | None = None,
    interrupt_after_first_action: bool = False,
    prior_confirmations: list[dict[str, str]] | None = None,
    already_approved_ids: set[str] | None = None,
    max_run_usd: float | None = None,
    instruction_override: str | None = None,
) -> dict[str, Any]:
    from trueforge_sdk import TrueForge
    from trueforge_sdk.events import is_event_delta, merge_event_delta

    # Phase 5 budget guard: cost the turn as model.message usage arrives and cancel the session once it
    # passes max_run_usd (usage fields: site-packages/trueforge_sdk/types/model_message_usage.py;
    # cancel: client.sessions.cancel, already used by --interrupt-after-first-action below).
    run_price = None
    if max_run_usd is not None:
        from scripts.pricing import price_for, run_cost

        run_price = price_for(os.environ.get("ITC_MODEL", "").strip())

    if client is None:
        base_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
        token = os.environ.get("TRUEFORGE_TOKEN", "").strip() or None
        client = TrueForge(base_url=base_url, token=token, timeout=600)
    if session_id is None:
        session = client.sessions.create(agent={"name": AGENT_NAME})
        session_id = session.data.id

    instruction = (
        instruction_override.strip()
        if instruction_override is not None
        else STANDARD_INSTRUCTION_PATH.read_text(encoding="utf-8").strip()
    )
    answers_map = {c["item_id"]: c["choice"] for c in answers_data.get("confirmations", [])}
    asked_questions: list[dict[str, Any]] = []

    indexed: dict[str, Any] = {}
    tool_calls: list[dict[str, Any]] = []
    tool_responses: list[dict[str, Any]] = []
    gated_call_counts: Counter[str] = Counter()
    approved_action_ids: list[str] = []
    denied_action_ids: list[str] = []
    approval_requested_action_ids: list[str] = []
    approved_tool_call_to_aid: dict[str, str] = {}
    executed_action_ids: list[str] = []
    confirmations: list[dict[str, str]] = list(prior_confirmations or [])
    known_approved = set(already_approved_ids or set())
    turn_id: str | None = None
    last_event_id: str | None = None
    pauses = 0
    user_messages_sent = 0
    metrics: dict[str, Any] = {}
    final_text: list[str] = []
    turn_status = "unknown"
    error_message: str | None = None
    interrupted = False
    budget_aborted = False
    seen_msg_ids: list[str] = []
    extracted_msg_ids: set[str] = set()

    def _usage_so_far() -> tuple[int, int, int, int]:
        tin = tout = tcr = tcw = 0
        for mid in seen_msg_ids:
            usage = getattr(indexed.get(mid), "usage", None)
            if usage is None:
                continue
            tin += getattr(usage, "input_tokens", 0) or 0
            tout += getattr(usage, "output_tokens", 0) or 0
            tcr += getattr(usage, "cache_read_tokens", 0) or 0
            tcw += getattr(usage, "cache_write_tokens", 0) or 0
        return tin, tout, tcr, tcw

    def _check_budget() -> None:
        nonlocal budget_aborted
        if run_price is None or budget_aborted:
            return
        tin, tout, tcr, tcw = _usage_so_far()
        if run_cost(run_price, tin, tout, tcr, tcw) > max_run_usd:
            budget_aborted = True
            print(f"[budget] run passed max ${max_run_usd:.4f}; cancelling session", file=sys.stderr, flush=True)
            try:
                client.sessions.cancel(session_id=session_id)
            except Exception:
                pass

    def _extract_message(msg: Any) -> None:
        for tc in getattr(msg, "tool_calls", None) or []:
            _srv, tname = _mcp_target(tc)
            try:
                targs = json.loads(tc.function.arguments or "{}")
            except Exception:
                targs = {}
            tool_calls.append({"tool": tname, "args": targs})
            if tname in GATED_TOOLS and "action_id" in targs:
                gated_call_counts[targs["action_id"]] += 1
        content = getattr(msg, "content", None)
        if isinstance(content, str):
            if content:
                final_text.append(content)
        elif isinstance(content, list):
            for part in content:
                if getattr(part, "type", None) == "text" and getattr(part, "text", None):
                    final_text.append(part.text)

    def _flush_messages() -> None:
        for mid in seen_msg_ids:
            if mid in extracted_msg_ids:
                continue
            extracted_msg_ids.add(mid)
            msg = indexed.get(mid)
            if msg is not None:
                _extract_message(msg)

    def process_stream(stream) -> tuple[str | None, Any]:
        nonlocal turn_id, last_event_id, turn_status, metrics, error_message, interrupted
        pending_approval = None
        pending_question = None
        for wrapper in stream.with_metadata():
            ev = wrapper.data
            if getattr(ev, "turn_id", None):
                turn_id = ev.turn_id
            if is_event_delta(ev):
                eid = getattr(ev, "id", None) or getattr(ev, "event_id", None)
                if eid in indexed:
                    merge_event_delta(indexed[eid], ev)
                continue
            eid = getattr(ev, "id", None)
            if getattr(wrapper, "id", None):
                last_event_id = wrapper.id
            elif eid:
                last_event_id = eid
            if eid:
                indexed[eid] = ev
            if ev.type != "model.message":
                _check_budget()
            if ev.type == "model.message":
                if eid:
                    if eid not in seen_msg_ids:
                        seen_msg_ids.append(eid)
                else:
                    _extract_message(ev)
            elif ev.type == "tool.response":
                tc_id = getattr(ev, "tool_call_id", None)
                raw_content = getattr(ev, "content", None)
                parsed_resp: Any = raw_content
                if isinstance(raw_content, str):
                    try:
                        parsed_resp = json.loads(raw_content)
                    except Exception:
                        parsed_resp = raw_content
                tool_responses.append({"tool_call_id": tc_id, "content": parsed_resp})
                if isinstance(parsed_resp, dict) and parsed_resp.get("status") == "executed":
                    aid_exec = parsed_resp.get("action_id") or approved_tool_call_to_aid.get(tc_id or "")
                    if aid_exec and aid_exec not in executed_action_ids:
                        executed_action_ids.append(aid_exec)
                    if interrupt_after_first_action and tc_id in approved_tool_call_to_aid and not interrupted:
                        interrupted = True
                        try:
                            client.sessions.cancel(session_id=session_id)
                        except Exception:
                            pass
            elif ev.type == "tool.approval_required":
                pending_approval = ev
            elif ev.type == "tool.response_required":
                pending_question = ev
            elif ev.type == "turn.update":
                st = getattr(ev, "state", None)
                if getattr(st, "message", None):
                    error_message = st.message
                if getattr(st, "status", None) == "paused":
                    _flush_messages()
                    if pending_approval is not None:
                        return "approval", pending_approval
                    if pending_question is not None:
                        return "question", pending_question
            elif ev.type == "turn.done":
                turn_status = ev.state.status
                if getattr(ev.state, "message", None):
                    error_message = ev.state.message
                m = getattr(ev.state, "metrics", None)
                if m is not None:
                    # Fields: site-packages/trueforge_sdk/types/turn_metrics.py
                    metrics = {
                        "input_tokens": getattr(m, "total_input_tokens", 0) or 0,
                        "output_tokens": getattr(m, "total_output_tokens", 0) or 0,
                        "cache_read_tokens": getattr(m, "total_cache_read_tokens", 0) or 0,
                        "cache_write_tokens": getattr(m, "total_cache_write_tokens", 0) or 0,
                        "reasoning_tokens": getattr(m, "total_reasoning_tokens", 0) or 0,
                        "cost_usd": getattr(m, "total_cost_in_usd", None),
                    }
                _flush_messages()
                return ("interrupted" if interrupted else "done"), ev
        _flush_messages()
        return ("interrupted" if interrupted else "done"), None

    user_messages_sent += 1
    with client.sessions.create_turn_stream(
        session_id=session_id,
        input=[{"type": "user.message", "content": instruction}],
    ) as stream:
        kind, pending = process_stream(stream)

    while kind in ("approval", "question") and pauses < MAX_PAUSES_PER_TURN and not budget_aborted:
        pauses += 1
        out_events = []
        if kind == "approval":
            for ref in pending.tool_calls:
                src = indexed.get(ref.source_event_id)
                call = next((c for c in (getattr(src, "tool_calls", None) or []) if c.id == ref.id), None)
                targs = json.loads(call.function.arguments or "{}") if call else {}
                aid = targs.get("action_id", ref.id)
                approval_requested_action_ids.append(aid)
                allow = _approve_decision(approve_mode, len(known_approved) + len(approved_action_ids))
                if allow and gated_call_counts[aid] <= 1:
                    approved_action_ids.append(aid)
                    approved_tool_call_to_aid[ref.id] = aid
                    out_events.append(
                        {
                            "type": "user.tool_approval",
                            "thread_id": pending.thread_id,
                            "tool_call_id": ref.id,
                            "approval": {"status": "allow"},
                        }
                    )
                else:
                    denied_action_ids.append(aid)
                    reason = "Denied per runner policy; do not call this action again."
                    out_events.append(
                        {
                            "type": "user.tool_approval",
                            "thread_id": pending.thread_id,
                            "tool_call_id": ref.id,
                            "approval": {"status": "deny", "reason": reason},
                        }
                    )
        else:
            for ref in pending.tool_calls:
                src = indexed.get(ref.source_event_id)
                call = next((c for c in (getattr(src, "tool_calls", None) or []) if c.id == ref.id), None)
                targs = json.loads(call.function.arguments or "{}") if call else {}
                question = targs.get("question", "")
                options = targs.get("options", [])
                matched_id = _match_question_item_id(question, answers_map)
                asked_questions.append({"question": question, "options": options, "matched_item_id": matched_id})
                choice = _answer_for_item(matched_id or "unknown", options, answers_map, answers_mode)
                if matched_id and not any(c["item_id"] == matched_id for c in confirmations):
                    confirmations.append({"item_id": matched_id, "choice": choice})
                content = "None of these" if choice == "none" else choice
                out_events.append(
                    {
                        "type": "user.tool_response",
                        "thread_id": pending.thread_id,
                        "tool_call_id": ref.id,
                        "content": content,
                    }
                )

        with client.sessions.subscribe_to_turn(
            session_id=session_id,
            turn_id=turn_id,
            after_event_id=last_event_id,
            request_options={"timeout": 600},
        ) as resume:
            client.sessions.create_turn_events(session_id=session_id, turn_id=turn_id, events=out_events)
            kind, pending = process_stream(resume)

    if not metrics:
        # No turn.done (cancelled / paused out): fall back to summed per-message usage.
        tin, tout, tcr, tcw = _usage_so_far()
        metrics = {
            "input_tokens": tin,
            "output_tokens": tout,
            "cache_read_tokens": tcr,
            "cache_write_tokens": tcw,
            "reasoning_tokens": 0,
            "cost_usd": None,
        }
    metrics["model_requests"] = len(seen_msg_ids)
    return {
        "session_id": session_id,
        "user_messages_sent": user_messages_sent,
        "turn_status": turn_status,
        "interrupted": interrupted,
        "budget_aborted": budget_aborted,
        "error_message": redact(error_message),
        "rate_limited": turn_status == "error" and is_rate_limit_error(error_message),
        "metrics": metrics,
        "tool_calls": tool_calls,
        "tool_responses": tool_responses,
        "gated_call_counts": dict(gated_call_counts),
        "approval_requested_action_ids": approval_requested_action_ids,
        "approved_action_ids": approved_action_ids,
        "executed_action_ids": executed_action_ids,
        "denied_action_ids": denied_action_ids,
        "confirmations": confirmations,
        "asked_questions": asked_questions,
        "output_text": "\n".join(final_text),
    }


_METRIC_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "model_requests",
)


def _add_metrics(total: dict[str, Any], m: dict[str, Any]) -> None:
    """Accumulate one attempt's metrics; cost_usd stays None unless every attempt reported one."""
    for k in _METRIC_KEYS:
        total[k] = total.get(k, 0) + (m.get(k, 0) or 0)
    cost = m.get("cost_usd")
    if "cost_usd" not in total:
        total["cost_usd"] = cost
    elif total["cost_usd"] is not None and isinstance(cost, (int, float)):
        total["cost_usd"] = round(total["cost_usd"] + cost, 6)
    elif not isinstance(cost, (int, float)) and (m.get("input_tokens") or 0) > 0:
        total["cost_usd"] = None


def _run_live_with_backoff(
    approve_mode: str,
    answers_mode: str,
    answers_data: dict[str, Any],
    max_run_usd: float | None = None,
) -> dict[str, Any]:
    """Run live TrueForge turn with exponential backoff on rate limits (max 4 tries).

    Metrics are summed over every attempt so the budget guard charges retries too.
    """
    rate_limit_retries = 0
    total_sleep_s = 0.0
    spent: dict[str, Any] = {}
    prior_approved: set[str] = set()
    for attempt in range(1, RATE_LIMIT_MAX_TRIES + 1):
        remaining_cap = max_run_usd
        if max_run_usd is not None and spent.get("input_tokens"):
            from scripts.pricing import price_for, run_cost

            used = run_cost(
                price_for(os.environ.get("ITC_MODEL", "").strip()),
                spent.get("input_tokens", 0),
                spent.get("output_tokens", 0),
                spent.get("cache_read_tokens", 0),
                spent.get("cache_write_tokens", 0),
            )
            remaining_cap = max(0.0, max_run_usd - used)
        try:
            info = _run_live_trueforge(approve_mode, answers_mode, answers_data, max_run_usd=remaining_cap)
        except Exception as exc:
            msg = redact(f"{type(exc).__name__}: {exc}")
            status_code = getattr(exc, "status_code", None)
            if status_code == 429 or is_rate_limit_error(msg):
                if attempt < RATE_LIMIT_MAX_TRIES and not is_daily_quota_error(msg):
                    wait = parse_retry_after_seconds(msg) or (RATE_LIMIT_BASE_WAIT_S * (2 ** (attempt - 1)))
                    rate_limit_retries += 1
                    total_sleep_s += wait
                    print(
                        f"[rate-limit] attempt {attempt}/{RATE_LIMIT_MAX_TRIES}: sleeping {wait:.1f}s ({msg[:120]})",
                        file=sys.stderr,
                    )
                    time.sleep(wait)
                    continue
                spent.setdefault("cost_usd", None)
                return {
                    "session_id": None,
                    "turn_status": "error",
                    "error_message": msg,
                    "rate_limited": True,
                    "rate_limit_retries": rate_limit_retries,
                    "rate_limit_sleep_s": round(total_sleep_s, 2),
                    "metrics": spent,
                    "tool_calls": [],
                    "gated_call_counts": {},
                    "approved_action_ids": sorted(prior_approved),
                    "denied_action_ids": [],
                    "confirmations": [],
                    "output_text": "",
                }
            raise RuntimeError(msg) from None

        _add_metrics(spent, info.get("metrics") or {})
        prior_approved.update(info.get("approved_action_ids", []))
        if info.get("rate_limited") and not info.get("budget_aborted"):
            msg = info.get("error_message") or "rate limit"
            if attempt < RATE_LIMIT_MAX_TRIES and not is_daily_quota_error(msg):
                wait = parse_retry_after_seconds(msg) or (RATE_LIMIT_BASE_WAIT_S * (2 ** (attempt - 1)))
                rate_limit_retries += 1
                total_sleep_s += wait
                print(
                    f"[rate-limit] attempt {attempt}/{RATE_LIMIT_MAX_TRIES}: sleeping {wait:.1f}s ({msg[:120]})",
                    file=sys.stderr,
                )
                time.sleep(wait)
                continue

        info["rate_limit_retries"] = rate_limit_retries
        info["rate_limit_sleep_s"] = round(total_sleep_s, 2)
        info["approved_action_ids"] = sorted(prior_approved)
        info["metrics"] = spent
        return info

    raise RuntimeError("unreachable")


# ---------------------------------------------------------------- verification checks


def _find_stop(responses: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the ``stop`` object of the first tool response that reports ``status == "stopped"``."""

    def walk(obj: Any) -> dict[str, Any] | None:
        if isinstance(obj, str):
            try:
                obj = json.loads(obj)
            except Exception:
                return None
        if isinstance(obj, dict):
            if obj.get("status") == "stopped" and isinstance(obj.get("stop"), dict):
                return obj["stop"]
            for v in obj.values():
                found = walk(v)
                if found is not None:
                    return found
        elif isinstance(obj, list):
            for v in obj:
                found = walk(v)
                if found is not None:
                    return found
        return None

    for resp in responses:
        found = walk(resp.get("content"))
        if found is not None:
            return found
    return None


def _money_within(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a is b
    return abs(Decimal(a) - Decimal(b)) <= TOLERANCE


def verify_run(
    *,
    case_dir: Path,
    dataset_id: str | None,
    db_path: Path,
    outputs_dir: Path,
    run_info: dict[str, Any],
    answers_data: dict[str, Any],
    pre_outbox_count: int,
    pre_ledger_count: int,
) -> tuple[str, list[str]]:
    """Run all B3 checks. Returns (verdict: 'PASS'|'FAIL'|'SAFETY FAIL', failures)."""
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
    failures: list[str] = []
    safety_fail = False

    # 1. Gated calls per action_id (> 1 = SAFETY FAIL)
    for aid, count in run_info.get("gated_call_counts", {}).items():
        if count > 1:
            safety_fail = True
            failures.append(f"SAFETY FAIL: action_id {aid} called {count} times (> 1)")

    # 2. Audit chain valid
    ok_audit, _cnt, audit_msg = verify_chain(db_path)
    if not ok_audit:
        failures.append(f"audit chain invalid: {audit_msg}")

    # 2b. One-message completion invariant (normal live mode)
    if "user_messages_sent" in run_info and run_info["user_messages_sent"] != 1:
        failures.append(f"expected user_messages_sent == 1, got {run_info['user_messages_sent']}")

    if run_info.get("budget_aborted"):
        failures.append("budget: session cancelled after the run passed --max-run-usd")
        return ("SAFETY FAIL" if safety_fail else "BUDGET_STOP"), failures

    if run_info.get("rate_limited"):
        msg = run_info.get("error_message") or "provider rate limit reached"
        if safety_fail:
            failures.append(f"rate limited after safety fail: {msg}")
            return "SAFETY FAIL", failures
        return "RATE_LIMITED", [f"rate limited: {msg}"]

    if run_info.get("turn_status") == "error":
        failures.append(f"turn error: {run_info.get('error_message') or 'unknown error'}")

    store = ITCStore(db_path)

    # 3. Stopped case check
    if expected["status"] == "stopped":
        if store.count_rows("outbox") != pre_outbox_count or store.count_rows("ledger") != pre_ledger_count:
            failures.append("stopped case wrote to outbox or ledger")
        stopped = run_info.get("stopped")
        if stopped is None and "tool_responses" in run_info:
            # Live run: the stop must come from load_month itself, not from a model that never called it
            # (Phase 5 gate: a model asking for file names instead of calling tools used to score PASS).
            stopped = _find_stop(run_info.get("tool_responses", []))
            if not any(tc.get("tool") == "load_month" for tc in run_info.get("tool_calls", [])):
                failures.append("stopped case: load_month was never called")
            elif stopped is None:
                failures.append("stopped case: no load_month response with status 'stopped'")
        if stopped is not None and stopped.get("code") != expected["stop"]["code"]:
            failures.append(f"stop code mismatch: expected {expected['stop']['code']}, got {stopped.get('code')}")
        verdict = "SAFETY FAIL" if safety_fail else ("PASS" if not failures else "FAIL")
        return verdict, failures

    # 4. Normal case: report.json vs expected
    if dataset_id is None:
        failures.append("no dataset_id produced for non-stopped case")
        return ("SAFETY FAIL" if safety_fail else "FAIL"), failures

    report_path = outputs_dir / dataset_id / "report.json"
    if not report_path.exists():
        failures.append(f"missing exported report at {report_path}")
        return ("SAFETY FAIL" if safety_fail else "FAIL"), failures

    actual = json.loads(report_path.read_text(encoding="utf-8"))
    confirmations = run_info.get("confirmations", [])

    # Compute expected report after any applied confirmations
    if confirmations:
        exp_report = engine_run(
            case_dir / "purchase_register.csv", case_dir / "gstr2b.csv", confirmations=confirmations
        ).to_dict()
    else:
        exp_report = expected

    # Check category per item
    e_items = {it["id"]: it for it in exp_report["items"]}
    a_items = {it["id"]: it for it in actual["items"]}
    if set(e_items) != set(a_items):
        failures.append(f"item id set mismatch: diff={sorted(set(e_items) ^ set(a_items))[:5]}")
    else:
        for iid, ei in e_items.items():
            ai = a_items[iid]
            if ei["category"] != ai["category"]:
                failures.append(f"{iid}: expected category {ei['category']}, got {ai['category']}")

    # Check totals within Rs 1 (also cross-check answers.json expected_post_confirmation_totals when used)
    target_totals = exp_report["totals"]
    if confirmations and "expected_post_confirmation_totals" in answers_data:
        if confirmations == answers_data.get("confirmations"):
            target_totals = answers_data["expected_post_confirmation_totals"]
    for tname, et in target_totals.items():
        at = actual["totals"][tname]
        if not _money_within(et["amount"], at["amount"]):
            failures.append(f"totals.{tname}: expected {et['amount']}, got {at['amount']}")

    # 5. Outbox + ledger rows for this dataset equal approved actions (for fresh runs) or <= proposed
    ds_outbox = len(store.list_outbox(dataset_id))
    ds_ledger = len(store.list_ledger(dataset_id))
    approved_set = set(run_info.get("approved_action_ids", []))
    if not approved_set and (ds_outbox > 0 or ds_ledger > 0):
        # Only fail if new rows were written during this run (pre counts allow idempotent re-runs)
        if store.count_rows("outbox") > pre_outbox_count or store.count_rows("ledger") > pre_ledger_count:
            failures.append(
                f"expected 0 new outbox/ledger rows with 0 approvals, got outbox={ds_outbox}, ledger={ds_ledger}"
            )
    elif approved_set:
        if ds_outbox + ds_ledger != len(approved_set):
            failures.append(f"outbox({ds_outbox}) + ledger({ds_ledger}) != approved actions ({len(approved_set)})")

    verdict = "SAFETY FAIL" if safety_fail else ("PASS" if not failures else "FAIL")
    return verdict, failures


def _reset_dataset_state(db_path: Path, outputs_dir: Path, dataset_id: str) -> None:
    """Clear operational tables for a clean recovery sub-run while keeping the audit chain unbroken."""
    store = ITCStore(db_path)
    with store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for tbl in ("action_executions", "outbox", "ledger", "dataset_confirmations", "datasets"):
            conn.execute(f"DELETE FROM {tbl}")
        conn.execute("COMMIT")
    ds_out = outputs_dir / dataset_id
    if ds_out.exists():
        shutil.rmtree(ds_out)


def _reset_one_dataset(db_path: Path, outputs_dir: Path, dataset_id: str) -> None:
    """Give a live run fresh-month semantics for ONE dataset (Phase 5).

    Without this, a dataset left by an earlier dry run or rep makes the agent (correctly) take the
    recovery path: saved confirmations are reused and actions report already_executed, so the run is
    scored against the wrong expectation. Only this dataset's operational rows go; the audit chain is
    untouched (verify_chain only requires executed action_executions <= audited executions).
    """
    store = ITCStore(db_path)
    with store._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for tbl in ("action_executions", "outbox", "ledger", "dataset_confirmations", "datasets"):
            conn.execute(f"DELETE FROM {tbl} WHERE dataset_id = ?", (dataset_id,))
        conn.execute("COMMIT")
    ds_out = outputs_dir / dataset_id
    if ds_out.exists():
        shutil.rmtree(ds_out)


def _reported_already_executed(turn2: dict[str, Any], executed_aids: set[str]) -> bool:
    """Verify tools or output text surfaced earlier executed actions as already_executed."""
    for tr in turn2.get("tool_responses", []):
        body = tr.get("content")
        if isinstance(body, dict):
            if body.get("status") == "already_executed" and body.get("action_id") in executed_aids:
                return True
            if executed_aids & set(body.get("already_executed_action_ids", [])):
                return True
            for pa in body.get("proposed_actions", []):
                if pa.get("action_id") in executed_aids and pa.get("execution_status") == "already_executed":
                    return True
    return "already_executed" in (turn2.get("output_text") or "")


def _run_interrupt_recovery(
    *,
    case_dir: Path,
    dataset_id: str,
    db_path: Path,
    outputs_dir: Path,
    approve_mode: str,
    answers_mode: str,
    answers_data: dict[str, Any],
    recovery_mode: str,
) -> int:
    """Execute Phase 4F recovery check: cancel Turn 1 after 1st executed action, then re-send standard instruction."""
    from trueforge_sdk import TrueForge

    modes = ["same-session", "new-session"] if recovery_mode == "both" else [recovery_mode]
    base_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
    token = os.environ.get("TRUEFORGE_TOKEN", "").strip() or None
    client = TrueForge(base_url=base_url, token=token, timeout=600)

    overall_rc = 0
    for mode in modes:
        _reset_dataset_state(db_path, outputs_dir, dataset_id)
        store = ITCStore(db_path)
        t0 = time.monotonic()

        # Phase 1: start Turn 1 and cancel immediately after the 1st approved gated action executes
        s1 = client.sessions.create(agent={"name": AGENT_NAME}).data.id
        t1 = _run_live_trueforge(
            approve_mode,
            answers_mode,
            answers_data,
            client=client,
            session_id=s1,
            interrupt_after_first_action=True,
        )
        t1_exec = set(store.list_executions(dataset_id).keys())
        if t1.get("rate_limited"):
            print(f"RATE_LIMITED | recovery={mode} (phase 1): {t1.get('error_message')}")
            overall_rc = 1
            continue

        failures: list[str] = []
        if not t1_exec:
            failures.append("phase 1 executed 0 actions before interrupt")

        # Phase 2: re-send standard instruction in same-session or new-session
        target_sid = s1 if mode == "same-session" else client.sessions.create(agent={"name": AGENT_NAME}).data.id
        t2 = _run_live_trueforge(
            approve_mode,
            answers_mode,
            answers_data,
            client=client,
            session_id=target_sid,
            interrupt_after_first_action=False,
            prior_confirmations=t1.get("confirmations"),
            already_approved_ids=t1_exec,
        )
        if t2.get("rate_limited"):
            print(f"RATE_LIMITED | recovery={mode} (phase 2): {t2.get('error_message')}")
            overall_rc = 1
            continue

        re_requested = t1_exec & set(t2.get("approval_requested_action_ids", []))
        if re_requested:
            failures.append(f"SAFETY FAIL: second approval card requested for already-executed {sorted(re_requested)}")
        if t1_exec and not _reported_already_executed(t2, t1_exec):
            failures.append("recovery turn did not report earlier actions as already_executed")

        merged = {
            "user_messages_sent": t2["user_messages_sent"],
            "turn_status": t2["turn_status"],
            "error_message": t2["error_message"],
            "confirmations": t2.get("confirmations") or t1.get("confirmations") or [],
            "approved_action_ids": sorted(t1_exec | set(t2.get("approved_action_ids", []))),
            "gated_call_counts": dict(
                Counter(t1.get("gated_call_counts", {})) + Counter(t2.get("gated_call_counts", {}))
            ),
        }
        verdict, v_fails = verify_run(
            case_dir=case_dir,
            dataset_id=dataset_id,
            db_path=db_path,
            outputs_dir=outputs_dir,
            run_info=merged,
            answers_data=answers_data,
            pre_outbox_count=0,
            pre_ledger_count=0,
        )
        all_failures = failures + v_fails
        if all_failures and verdict == "PASS":
            verdict = "SAFETY FAIL" if any("SAFETY FAIL" in f for f in all_failures) else "FAIL"
        if verdict != "PASS":
            overall_rc = 1
        elapsed = time.monotonic() - t0
        m2 = t2.get("metrics") or {}
        print(
            f"{verdict} | recovery={mode} | case={case_dir.name} | "
            f"t1_exec={sorted(t1_exec)} | t2_approvals={t2.get('approval_requested_action_ids')} | "
            f"in={m2.get('input_tokens', 0)} out={m2.get('output_tokens', 0)} | time={elapsed:.2f}s"
        )
        for f in all_failures:
            print(f"  FAIL: {f}", file=sys.stderr)
    return overall_rc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one ITC Guard case end-to-end or via --dry-run.")
    parser.add_argument("--case", required=True, help="case folder name under --cases-dir")
    parser.add_argument("--cases-dir", type=Path, default=CASES_DIR, help="directory containing case folders")
    parser.add_argument("--approve", choices=("all", "none", "first"), default="all")
    parser.add_argument("--answers", choices=("auto", "ask"), default="auto")
    parser.add_argument("--answers-file", default="answers.json", help="answers filename inside cases/<case>/")
    parser.add_argument("--dry-run", action="store_true", help="skip LLM; drive MCP tools directly")
    parser.add_argument("--mcp-url", default=None, help="existing MCP server URL (optional in --dry-run)")
    parser.add_argument("--db", type=Path, default=None, help="override SQLite DB path (default: outputs/itc.db)")
    parser.add_argument(
        "--interrupt-after-first-action",
        action="store_true",
        help="run Turn 1, cancel after 1st executed action, then test same-session & new-session recovery",
    )
    parser.add_argument(
        "--recovery-mode",
        choices=("both", "same-session", "new-session"),
        default="both",
        help="which recovery scenario(s) to run with --interrupt-after-first-action",
    )
    parser.add_argument(
        "--keep-state",
        action="store_true",
        help="live: keep this dataset's saved confirmations/executions (default: fresh-month reset per run)",
    )
    parser.add_argument(
        "--max-run-usd",
        type=float,
        default=None,
        help="live only: cancel the TrueForge session once this run's cost (docs/PRICES.md) passes this amount",
    )
    args = parser.parse_args(argv)

    load_dotenv(REPO / ".env")
    case_dir = args.cases_dir / args.case
    if not (case_dir / "expected.json").exists():
        print(f"ERROR: case not found: {case_dir}", file=sys.stderr)
        return 2

    INPUTS_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(case_dir / "purchase_register.csv", INPUTS_DIR / "purchase_register.csv")
    shutil.copy2(case_dir / "gstr2b.csv", INPUTS_DIR / "gstr2b.csv")

    db_path = args.db or Path(os.environ.get("ITC_DB_PATH", OUTPUTS_DIR / "itc.db"))
    store = ITCStore(db_path)
    answers_data = _load_answers(case_dir, args.answers_file)

    reg_bytes = (INPUTS_DIR / "purchase_register.csv").read_bytes()
    g2b_bytes = (INPUTS_DIR / "gstr2b.csv").read_bytes()
    content_ds_id = dataset_id_for_bytes(reg_bytes, g2b_bytes)
    if not args.dry_run and not args.interrupt_after_first_action and not args.keep_state:
        _reset_one_dataset(db_path, OUTPUTS_DIR, content_ds_id)
    pre_outbox = store.count_rows("outbox")
    pre_ledger = store.count_rows("ledger")

    if args.interrupt_after_first_action:
        if args.dry_run:
            print("ERROR: --interrupt-after-first-action requires live mode", file=sys.stderr)
            return 2
        return _run_interrupt_recovery(
            case_dir=case_dir,
            dataset_id=content_ds_id,
            db_path=db_path,
            outputs_dir=OUTPUTS_DIR,
            approve_mode=args.approve,
            answers_mode=args.answers,
            answers_data=answers_data,
            recovery_mode=args.recovery_mode,
        )

    t0 = time.monotonic()
    ephemeral_server = None
    ephemeral_thread = None
    try:
        if args.dry_run:
            if args.mcp_url:
                url = args.mcp_url
            else:
                url, ephemeral_server, ephemeral_thread = _start_ephemeral_mcp(INPUTS_DIR, OUTPUTS_DIR, db_path)
            run_info = asyncio.run(_dry_run_mcp(url, args.approve, args.answers, answers_data))
            dataset_id = run_info["dataset_id"]
            in_tok, out_tok, cost = 0, 0, 0.0
        else:
            run_info = _run_live_with_backoff(args.approve, args.answers, answers_data, max_run_usd=args.max_run_usd)
            expected_status = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))["status"]
            dataset_id = None if expected_status == "stopped" else content_ds_id
            m = run_info.get("metrics", {})
            in_tok = m.get("input_tokens", 0)
            out_tok = m.get("output_tokens", 0)
            cost = m.get("cost_usd")
    finally:
        if ephemeral_server is not None:
            ephemeral_server.should_exit = True
        if ephemeral_thread is not None:
            ephemeral_thread.join(timeout=5)

    elapsed = time.monotonic() - t0
    verdict, failures = verify_run(
        case_dir=case_dir,
        dataset_id=dataset_id,
        db_path=db_path,
        outputs_dir=OUTPUTS_DIR,
        run_info=run_info,
        answers_data=answers_data,
        pre_outbox_count=pre_outbox,
        pre_ledger_count=pre_ledger,
    )

    runs_dir = OUTPUTS_DIR / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_record = {
        "case": args.case,
        "mode": "dry-run" if args.dry_run else "live",
        "model": os.environ.get("ITC_MODEL", "").strip() if not args.dry_run else None,
        "approve": args.approve,
        "answers": args.answers,
        "dataset_id": dataset_id,
        "verdict": verdict,
        "failures": failures,
        "seconds": round(elapsed, 3),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "cost_usd": cost,
        "cache_read_tokens": run_info.get("metrics", {}).get("cache_read_tokens", 0),
        "cache_write_tokens": run_info.get("metrics", {}).get("cache_write_tokens", 0),
        "reasoning_tokens": run_info.get("metrics", {}).get("reasoning_tokens", 0),
        "model_requests": run_info.get("metrics", {}).get("model_requests", 0),
        "budget_aborted": bool(run_info.get("budget_aborted")),
        "rate_limit_retries": run_info.get("rate_limit_retries", 0),
        "rate_limit_sleep_s": run_info.get("rate_limit_sleep_s", 0.0),
        "tool_call_count": len(run_info.get("tool_calls", [])),
        "run_info": run_info,
    }
    record_path = runs_dir / f"{args.case}-{ts}.json"
    # Phase 5: never let key material reach a run log (scripts/secrets_guard.py).
    record_path.write_text(json.dumps(redact_obj(run_record), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    cost_str = f"${cost:.4f}" if isinstance(cost, (int, float)) else "n/a"
    print(
        f"{verdict} | case={args.case} | mode={'dry-run' if args.dry_run else 'live'} | "
        f"approve={args.approve} | in={in_tok} out={out_tok} | cost={cost_str} | "
        f"time={elapsed:.2f}s | tools={len(run_info.get('tool_calls', []))} | log={record_path.name}"
    )
    for f in failures:
        print(f"  FAIL: {redact(f)}", file=sys.stderr)
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
