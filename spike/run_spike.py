"""Phase 1 spike: prove registration, approval gating and idempotency end to end through TrueForge.

Steps: register the spike MCP server, create/update agent `itc-guard-spike` with `post_test_entry`
gated by name, open a session, ask it to post key=A note=hi, check the approval event arrives before
any row exists, allow it, check one row; ask again, allow, check still one row and "already posted".

Usage:  python spike/run_spike.py [--list-models]
Needs:  TrueForge running (scripts/start_trueforge.ps1), spike/hello_server.py running, a model
        provider configured in the TrueForge UI. Settings come from env / .env (see .env.example).

Every TrueForge call follows docs/PLATFORM_NOTES.md; the section is cited at each call.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from trueforge_sdk import RemoteMcpServerManifest, TrueForge
from trueforge_sdk.events import is_event_delta, merge_event_delta

REPO = Path(__file__).resolve().parent.parent
SERVER_NAME = "itc-guard-spike"
AGENT_NAME = "itc-guard-spike"
GATED_TOOL = "post_test_entry"

INSTRUCTIONS = (
    "You are a test agent for a platform spike. When the user asks you to post a test entry, "
    f"call {GATED_TOOL} exactly once with the exact key and note they give, even if you think it "
    "was posted before: the server decides what happens. Then report the tool's status field "
    "verbatim in one short sentence. Do not call any other tool unless asked."
)


def load_dotenv(path: Path) -> None:
    """Minimal .env reader; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def db_path() -> Path:
    return Path(os.environ.get("SPIKE_DB", REPO / "outputs" / "spike.db"))


def db_count() -> int:
    if not db_path().exists():
        return 0
    with sqlite3.connect(db_path()) as conn:
        try:
            (count,) = conn.execute("SELECT COUNT(*) FROM entries").fetchone()
        except sqlite3.OperationalError:  # table not created yet
            return 0
    return count


def reset_db() -> None:
    if db_path().exists():
        with sqlite3.connect(db_path()) as conn:
            conn.execute("DROP TABLE IF EXISTS entries")


def mcp_target(call: Any) -> tuple[str | None, str]:
    """(server, tool) behind a tool call.

    docs/PLATFORM_NOTES.md section 6; docs/api/use-agent.mdx "Approve a tool until an expiry":
    preloaded tools carry tool_info.type == "mcp"; deferred ones arrive as `call_tool` with
    `mcp_server` / `tool_name` in the arguments.
    """
    info = call.tool_info
    if info.type == "mcp":
        return info.server_name, info.name
    if info.name == "call_tool":
        args = json.loads(call.function.arguments or "{}")
        return args.get("mcp_server"), args.get("tool_name", "call_tool")
    return None, info.name


@dataclass
class TurnResult:
    status: str = "unknown"
    error: str | None = None
    output: str | None = None
    metrics: Any = None
    approvals: list[dict[str, Any]] = field(default_factory=list)
    tool_responses: list[str] = field(default_factory=list)
    event_types: list[str] = field(default_factory=list)
    usage_in: int = 0
    usage_out: int = 0


Decider = Callable[[str | None, str, dict[str, Any]], bool]

# TrueForge resets its iteration counter on every pause (TurnHandle.ts -> resetRunningPhaseMetrics),
# so iteration_limit does not bound a turn that keeps asking for approval. The client must.
MAX_ALLOWS_PER_TURN = 1
MAX_PAUSES_PER_TURN = 5
DENY_REPEAT_REASON = "Already approved once this turn. Do not call it again; report the status you received."


def run_turn(client: TrueForge, session_id: str, message: str, decide: Decider) -> TurnResult:
    """Stream one turn, answering approval pauses until turn.done.

    A call is allowed only if `decide` says so and fewer than MAX_ALLOWS_PER_TURN were allowed
    this turn; after MAX_PAUSES_PER_TURN pauses the session is cancelled.
    Streaming and the pause loop follow docs/PLATFORM_NOTES.md sections 5 and 6
    (docs/api/use-agent.mdx "Create and stream a turn", "Handle pauses", "Tool approvals").
    """
    result = TurnResult()
    index: dict[str, Any] = {}
    state: dict[str, str | None] = {"turn_id": None, "last_event_id": None}

    def consume(stream: Any) -> list[tuple[Any, int]] | None:
        """Read until paused (returns pending approval events + ledger rows then) or done (None)."""
        pending: list[tuple[Any, int]] = []
        for event in stream:
            state["last_event_id"] = event.id
            result.event_types.append(event.type)
            if event.type == "turn.created":
                state["turn_id"] = event.turn_id
            if is_event_delta(event):
                base = index.get(event.id)
                if base is not None:
                    merge_event_delta(base, event)
            else:
                index[event.id] = event
            if event.type == "tool.approval_required":
                # Snapshot the ledger at the moment the gate fires: the row must not exist yet.
                pending.append((event, db_count()))
            elif event.type == "tool.response":
                result.tool_responses.append(str(event.content))
            elif event.type == "tool.response_required":
                raise RuntimeError("Unexpected ask-user pause in the spike (ask_user_questions is off).")
            elif event.type == "turn.update" and event.state.status == "paused":
                return pending
            elif event.type == "turn.done":
                result.status = event.state.status
                result.error = getattr(event.state, "message", None) or getattr(event.state, "reason", None)
                result.metrics = getattr(event.state, "metrics", None)
                output = getattr(event.state, "output", None)
                result.output = None if output is None else str(output.content)
                return None
        raise RuntimeError("Stream ended without turn.done or a pause; resubscribe not implemented in the spike.")

    # Section 5: create_turn_stream.
    with client.sessions.create_turn_stream(
        session_id=session_id, input=[{"type": "user.message", "content": message}]
    ) as stream:
        pending = consume(stream)

    pauses = 0
    while pending is not None:
        if not pending:
            raise RuntimeError("Turn paused with no approval request to answer.")
        pauses += 1
        if pauses > MAX_PAUSES_PER_TURN:
            client.sessions.cancel(session_id=session_id)  # docs/api/use-agent.mdx "Cancel a turn"
            result.status = "aborted-by-runner"
            result.error = f"more than {MAX_PAUSES_PER_TURN} approval pauses in one turn"
            break
        answers = []
        for approval_event, rows_at_event in pending:
            for ref in approval_event.tool_calls:
                msg = index.get(ref.source_event_id)
                call = next((tc for tc in (msg.tool_calls or []) if tc.id == ref.id), None) if msg else None
                if call is None:
                    raise RuntimeError(f"Cannot find tool call {ref.id} in model.message {ref.source_event_id}.")
                server, tool = mcp_target(call)
                args = json.loads(call.function.arguments or "{}")
                allowed_so_far = sum(1 for a in result.approvals if a["allowed"])
                allow = decide(server, tool, args) and allowed_so_far < MAX_ALLOWS_PER_TURN
                result.approvals.append({"db_rows_at_approval_event": rows_at_event, "server": server,
                                         "tool": tool, "args": args, "allowed": allow})
                print(f"    approval requested: {server}/{tool} args={json.dumps(args)} -> {'allow' if allow else 'deny'}")
                answers.append({
                    "type": "user.tool_approval",
                    "thread_id": approval_event.thread_id,
                    "tool_call_id": ref.id,
                    "approval": {"status": "allow"} if allow else {"status": "deny", "reason": DENY_REPEAT_REASON},
                })
        # Section 6: subscribe (lazy until iterated; after_event_id makes it replay-safe), send, read.
        with client.sessions.subscribe_to_turn(
            session_id=session_id,
            turn_id=state["turn_id"],
            after_event_id=state["last_event_id"],
            request_options={"timeout": 600},
        ) as resume:
            client.sessions.create_turn_events(session_id=session_id, turn_id=state["turn_id"], events=answers)
            pending = consume(resume)

    # Cross-check turn.done metrics against per-call usage (docs/api/use-agent.mdx "model.message").
    for event in index.values():
        usage = getattr(event, "usage", None) if event.type == "model.message" else None
        if usage is not None:
            result.usage_in += usage.input_tokens or 0
            result.usage_out += usage.output_tokens or 0
    return result


def tool_statuses(responses: list[str]) -> list[str | None]:
    """`status` field of each tool.response.

    TrueForge forwards the MCP structuredContent, and mcp 2.3 wraps a `-> str` return as
    {"result": "<json text>"}, so the payload can be JSON inside JSON.
    """
    statuses = []
    for raw in responses:
        value: Any = raw
        for _ in range(3):
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    break
            elif isinstance(value, dict) and "status" not in value and isinstance(value.get("result"), str):
                value = value["result"]
            else:
                break
        statuses.append(value.get("status") if isinstance(value, dict) else None)
    return statuses


def tokens(metrics: Any) -> dict[str, Any]:
    if metrics is None:
        return {}
    keys = ("total_input_tokens", "total_output_tokens", "total_tokens", "total_cost_in_usd")
    return {k: getattr(metrics, k, None) for k in keys}


def choose_model(client: TrueForge) -> str | None:
    configured = os.environ.get("ITC_MODEL", "").strip()
    models = client.models.list().data  # docs/PLATFORM_NOTES.md section 3 (models.list)
    names = [m.name for m in models]
    print(f"  models configured in TrueForge: {names or 'none'}")
    if configured:
        if configured not in names:
            print(f"  WARNING: ITC_MODEL={configured} is not in that list; using it anyway.")
        return configured
    return names[0] if names else None


def print_manual_model_steps() -> None:
    print(
        "\nMANUAL STEP NEEDED: no model is configured in TrueForge.\n"
        "  1. Open http://localhost:8790 -> Settings -> Models.\n"
        "  2. Add your provider (hackathon credits key) and save. Enter the key in the UI only.\n"
        "  3. Re-run: python spike/run_spike.py --list-models, put the chosen name in .env as ITC_MODEL.\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--list-models", action="store_true", help="print configured models and exit")
    args = parser.parse_args()
    load_dotenv(REPO / ".env")

    base_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790")
    mcp_url = os.environ.get("ITC_MCP_URL", "http://127.0.0.1:8765/mcp")
    token = os.environ.get("TRUEFORGE_TOKEN") or None
    # Section 1: connect. timeout=600 for long SSE turns.
    client = TrueForge(base_url=base_url, timeout=600, **({"token": token} if token else {}))

    print(f"[1] TrueForge at {base_url}")
    model = choose_model(client)
    if args.list_models:
        return 0
    if model is None:
        print_manual_model_steps()
        return 2
    print(f"  using model: {model}")

    print(f"[2] Register MCP server '{SERVER_NAME}' -> {mcp_url}")
    # Section 2: settings.mcp_servers.create_or_update (idempotent by name).
    client.settings.mcp_servers.create_or_update(
        manifest=RemoteMcpServerManifest(
            name=SERVER_NAME,
            description="ITC Guard phase 1 spike: count_entries (read) and post_test_entry (gated write).",
            type="remote",
            url=mcp_url,
        )
    )
    tools = client.mcp_servers.list_tools(name=SERVER_NAME).data
    for t in tools:
        print(f"  tool {t.get('name')}: annotations={json.dumps(t.get('annotations'))}")
    assert {t.get("name") for t in tools} >= {"count_entries", GATED_TOOL}, "TrueForge does not see both spike tools"

    print(f"[3] Create/update agent '{AGENT_NAME}' (approval by name on {GATED_TOOL})")
    manifest = {
        "model": {"type": "fixed", "name": model},
        "instructions": INSTRUCTIONS,
        "mcp_servers": [{
            "name": SERVER_NAME,
            "enable_tools": ["@all"],
            "require_approval_for_tools": [GATED_TOOL],
            "preload": True,
        }],
        "config": {
            "generative_ui": {"enabled": False},
            "ask_user_questions": {"enabled": False},
            "dynamic_sub_agents": {"enabled": False},
            "sandbox": {"enabled": False},
            "memory": {"enabled": False},
            "iteration_limit": 10,
        },
    }
    description = "ITC Guard phase 1 platform spike (synthetic data only)."
    # Section 3: agents.list is a substring filter, so match the exact name before update vs create.
    existing = next((a for a in client.agents.list(agent_name=AGENT_NAME) if a.name == AGENT_NAME), None)
    if existing:
        client.agents.update(agent_id=existing.id, manifest=manifest, description=description)
        print(f"  updated agent id={existing.id}")
    else:
        created = client.agents.create(name=AGENT_NAME, description=description, manifest=manifest)
        print(f"  created agent id={created.data.id}")

    reset_db()
    print(f"[4] Reset spike ledger ({db_path()}); rows={db_count()}")

    # Section 4: open a session on the saved agent.
    session_id = client.sessions.create(agent={"name": AGENT_NAME}).data.id
    print(f"[5] Session {session_id}")

    def allow_gated(server: str | None, tool: str, tool_args: dict[str, Any]) -> bool:
        return server == SERVER_NAME and tool == GATED_TOOL

    checks: list[tuple[str, bool]] = []

    print("[6] Turn 1: post key=A note=hi")
    t1 = run_turn(client, session_id, "Post a test entry with key=A and note=hi.", allow_gated)
    rows_after_t1 = db_count()
    print(f"    status={t1.status} rows={rows_after_t1} tool_responses={t1.tool_responses}")
    print(f"    reply: {t1.output}" + (f"  error: {t1.error}" if t1.error else ""))
    checks += [
        ("T1 approval-required event arrived", len(t1.approvals) >= 1),
        ("T1 no row existed when approval was requested", bool(t1.approvals) and t1.approvals[0]["db_rows_at_approval_event"] == 0),
        ("T1 gated call was post_test_entry(key=A)", bool(t1.approvals) and t1.approvals[0].get("tool") == GATED_TOOL and t1.approvals[0].get("args", {}).get("key") == "A"),
        ("T1 turn done", t1.status == "done"),
        ("T1 exactly 1 row after approval", rows_after_t1 == 1),
        ("T1 tool said posted", "posted" in tool_statuses(t1.tool_responses)),
    ]

    print("[7] Turn 2: post key=A note=hi again")
    t2 = run_turn(client, session_id, "Post a test entry with key=A and note=hi again.", allow_gated)
    rows_after_t2 = db_count()
    print(f"    status={t2.status} rows={rows_after_t2} tool_responses={t2.tool_responses}")
    print(f"    reply: {t2.output}" + (f"  error: {t2.error}" if t2.error else ""))
    checks += [
        ("T2 approval-required event arrived", len(t2.approvals) >= 1),
        ("T2 gated call allowed", any(a["allowed"] and a["tool"] == GATED_TOOL for a in t2.approvals)),
        ("T2 turn done", t2.status == "done"),
        ("T2 still exactly 1 row", rows_after_t2 == 1),
        ("T2 tool said already posted", "already posted" in tool_statuses(t2.tool_responses)),
    ]

    print("[8] Tokens")
    total_tokens, total_cost = 0, 0.0
    for name, t in (("turn 1", t1), ("turn 2", t2)):
        m = tokens(t.metrics)
        total_tokens += m.get("total_tokens") or 0
        total_cost += m.get("total_cost_in_usd") or 0.0
        print(f"    {name}: turn.done metrics {m}")
        print(f"    {name}: sum of model.message usage in={t.usage_in} out={t.usage_out}")
    print(f"    total: {total_tokens} tokens, ${total_cost:.6f}")

    print("[9] Checks")
    for label, ok in checks:
        print(f"    {'PASS' if ok else 'FAIL'}  {label}")
    passed = all(ok for _, ok in checks)
    print(f"\nSPIKE {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
