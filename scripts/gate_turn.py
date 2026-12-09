"""Phase 5 gate: one trivial turn on a model through the itc-guard agent, costed and logged.

  python scripts/gate_turn.py --model tfy-gateway/claude-haiku-4-5 --budget-usd 0.05

Points the itc-guard agent at --model (scripts/setup_agent.py, idempotent), opens a session, sends one
short message, and records status, error text (redacted), tokens, gateway cost and our cost
(docs/PRICES.md) in outputs/runs/gate-<ts>.json and the spend ledger. Refuses to start when the
worst case of a trivial turn would pass --budget-usd or the phase cap.

APIs: sessions.create / create_turn_stream / turn.done metrics -> docs/PLATFORM_NOTES.md sections 4, 5, 8.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts import pricing  # noqa: E402
from scripts.run_case import AGENT_NAME, OUTPUTS_DIR, load_dotenv  # noqa: E402
from scripts.secrets_guard import redact, redact_obj  # noqa: E402
from scripts.setup_agent import setup_agent  # noqa: E402

TRIVIAL_MESSAGE = "Reply with the single word OK. Do not call any tools."
TRIVIAL_WORST_TOKENS = (40_000, 2_000)  # instructions + 8 tool schemas ~8k; x5 headroom


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One trivial, costed turn on a model (Phase 5 gate).")
    parser.add_argument("--model", default=None, help="TrueForge model FQN (default ITC_MODEL)")
    parser.add_argument("--budget-usd", type=float, required=True)
    parser.add_argument("--message", default=TRIVIAL_MESSAGE)
    args = parser.parse_args(argv)

    load_dotenv(REPO / ".env")
    model = (args.model or os.environ.get("ITC_MODEL", "")).strip()
    os.environ["ITC_MODEL"] = model
    price = pricing.price_for(model)
    worst = pricing.run_cost(price, *TRIVIAL_WORST_TOKENS, worst_tier=True)
    left = min(args.budget_usd, pricing.phase_cap_usd() - pricing.ledger_total())
    if worst > left:
        print(f"[budget] refusing: worst case ${worst:.4f} > remaining ${left:.4f}")
        return 3

    base_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
    token = os.environ.get("TRUEFORGE_TOKEN", "").strip() or None
    mcp_url = os.environ.get("ITC_MCP_URL", "http://127.0.0.1:8765/mcp").strip()
    action, aid = setup_agent(base_url=base_url, token=token, model_name=model, mcp_url=mcp_url)
    print(f"[setup_agent] {action} itc-guard (id={aid}) -> model={model}", flush=True)

    from trueforge_sdk import TrueForge

    client = TrueForge(base_url=base_url, token=token, timeout=300)
    t0 = time.monotonic()
    status, message, metrics, text, requests = "unknown", "", {}, [], 0
    try:
        sid = client.sessions.create(agent={"name": AGENT_NAME}).data.id
        with client.sessions.create_turn_stream(
            session_id=sid, input=[{"type": "user.message", "content": args.message}]
        ) as stream:
            for w in stream.with_metadata():
                ev = w.data
                if ev.type == "model.message" and getattr(ev, "id", None):
                    requests += 1
                    content = getattr(ev, "content", None)
                    if isinstance(content, str) and content:
                        text.append(content)
                    elif isinstance(content, list):
                        text.extend(p.text for p in content if getattr(p, "text", None))
                if ev.type == "turn.done":
                    status = ev.state.status
                    message = getattr(ev.state, "message", None) or ""
                    m = getattr(ev.state, "metrics", None)
                    if m is not None:
                        metrics = {
                            "input_tokens": m.total_input_tokens or 0,
                            "output_tokens": m.total_output_tokens or 0,
                            "cache_read_tokens": m.total_cache_read_tokens or 0,
                            "cache_write_tokens": m.total_cache_write_tokens or 0,
                            "reasoning_tokens": m.total_reasoning_tokens or 0,
                            "gateway_cost_usd": m.total_cost_in_usd,
                        }
                    break
    except Exception as exc:
        status, message = "exception", f"{type(exc).__name__}: {exc}"
    secs = round(time.monotonic() - t0, 2)

    ours = pricing.run_cost(
        price,
        metrics.get("input_tokens", 0),
        metrics.get("output_tokens", 0),
        metrics.get("cache_read_tokens", 0),
        metrics.get("cache_write_tokens", 0),
    )
    charged = pricing.charged_cost(ours, metrics.get("gateway_cost_usd"))
    if not metrics and status != "done":
        charged = worst  # unknown usage: charge the worst case, never zero
    record = {
        "kind": "gate-trivial",
        "model": model,
        "status": status,
        "error_message": redact(message),
        "seconds": secs,
        "model_requests": requests,
        **metrics,
        "our_cost_usd": ours,
        "charged_usd": charged,
        "reply": redact("\n".join(text))[:500],
    }
    runs = OUTPUTS_DIR / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    path = runs / f"gate-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    path.write_text(json.dumps(redact_obj(record), indent=2) + "\n", encoding="utf-8")
    pricing.append_ledger(
        {
            "label": "gate",
            "case": "trivial-turn",
            "model": model,
            "verdict": status,
            "input_tokens": metrics.get("input_tokens", 0),
            "output_tokens": metrics.get("output_tokens", 0),
            "model_requests": requests,
            "our_cost_usd": ours,
            "gateway_cost_usd": metrics.get("gateway_cost_usd"),
            "charged_usd": charged,
            "seconds": secs,
            "log": path.name,
        }
    )
    gw = metrics.get("gateway_cost_usd")
    gw_str = "n/a" if gw is None else f"${gw:.5f}"
    print(
        f"{status} | model={model} | in={metrics.get('input_tokens', 0)} out={metrics.get('output_tokens', 0)} "
        f"| requests={requests} | ours=${ours:.5f} gateway={gw_str} | {secs}s | log={path.name}"
    )
    if message:
        print(f"  message: {redact(message)[:400]}")
    print(f"  reply: {record['reply'][:200]!r}")
    print(
        f"[budget] charged ${charged:.5f} | phase spent ${pricing.ledger_total():.4f} / ${pricing.phase_cap_usd():.2f}"
    )
    return 0 if status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
