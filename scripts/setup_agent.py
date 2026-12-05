"""Idempotent TrueForge setup for ITC Guard (MCP server + agent).

Registers remote MCP server `itc-guard` (http://127.0.0.1:8765/mcp) and creates or updates
agent `itc-guard` using exact name matching (docs/PLATFORM_NOTES.md sections 2, 3, and gotcha 6).

APIs cited:
- client.settings.mcp_servers.create_or_update(manifest=RemoteMcpServerManifest(...)):
  docs/PLATFORM_NOTES.md section 2; refs/trueforge/python/trueforge_sdk/reference.md
- client.agents.list(agent_name=...), client.agents.create(...), client.agents.update(...):
  docs/PLATFORM_NOTES.md section 3; .venv/Lib/site-packages/trueforge_sdk/agents/client.py
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
MCP_SERVER_NAME = "itc-guard"
AGENT_NAME = "itc-guard"
AGENT_DESCRIPTION = (
    "Reconciles one GSTIN's GSTR-2B (B2B) against its purchase register for one month "
    "with human-approved vendor follow-ups and duplicate-reversal entries."
)
INSTRUCTIONS_PATH = REPO / "agent" / "instructions.md"
GATED_TOOLS = ["send_vendor_email", "post_journal_entry"]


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


def build_agent_manifest(model_name: str, instructions: str) -> dict[str, Any]:
    """Build the TrueForge agent manifest (docs/PLATFORM_NOTES.md section 3)."""
    if not model_name or not model_name.strip():
        raise ValueError("ITC_MODEL is empty")
    return {
        "model": {"type": "fixed", "name": model_name.strip()},
        "instructions": instructions,
        "mcp_servers": [
            {
                "name": MCP_SERVER_NAME,
                "enable_tools": ["@all"],
                "require_approval_for_tools": list(GATED_TOOLS),
                "preload": True,
            }
        ],
        "config": {
            "generative_ui": {"enabled": True},
            "ask_user_questions": {"enabled": True},
            "dynamic_sub_agents": {"enabled": False},
            "sandbox": {"enabled": False},
            "memory": {"enabled": False},
            "iteration_limit": 30,
        },
    }


def find_exact_agent(agents: list[Any], target_name: str) -> Any | None:
    """Exact name match on agents.list() results.

    agents.list(agent_name=...) is a case-insensitive substring filter
    (docs/PLATFORM_NOTES.md section 3 & gotcha 6), so we must compare exact names.
    """
    for agent in agents:
        name = agent.get("name") if isinstance(agent, dict) else getattr(agent, "name", None)
        if name == target_name:
            return agent
    return None


def setup_agent(
    *,
    base_url: str,
    token: str | None,
    model_name: str,
    mcp_url: str,
    instructions_path: Path = INSTRUCTIONS_PATH,
) -> tuple[str, str]:
    """Register MCP server and create/update the agent idempotently. Returns (action, agent_id)."""
    from trueforge_sdk import RemoteMcpServerManifest, TrueForge

    instructions = instructions_path.read_text(encoding="utf-8")
    manifest = build_agent_manifest(model_name, instructions)

    client = TrueForge(base_url=base_url, token=token or None, timeout=60)
    client.settings.mcp_servers.create_or_update(
        manifest=RemoteMcpServerManifest(
            name=MCP_SERVER_NAME,
            description="ITC Guard deterministic GST GSTR-2B reconciliation MCP server",
            type="remote",
            url=mcp_url,
        )
    )

    listed = client.agents.list(agent_name=AGENT_NAME)
    existing_agents = listed.data if hasattr(listed, "data") else list(listed)
    existing = find_exact_agent(existing_agents, AGENT_NAME)

    if existing is None:
        created = client.agents.create(name=AGENT_NAME, description=AGENT_DESCRIPTION, manifest=manifest)
        agent_id = created.data.id if hasattr(created, "data") else created.id
        return "created", str(agent_id)

    agent_id = existing["id"] if isinstance(existing, dict) else existing.id
    client.agents.update(agent_id=agent_id, description=AGENT_DESCRIPTION, manifest=manifest)
    return "updated", str(agent_id)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Register itc-guard MCP server and agent in TrueForge.")
    parser.add_argument("--env-file", type=Path, default=REPO / ".env")
    args = parser.parse_args(argv)

    load_dotenv(args.env_file)
    model_name = os.environ.get("ITC_MODEL", "").strip()
    if not model_name:
        print(
            "ERROR: ITC_MODEL is not set. Copy .env.example to .env and set ITC_MODEL=<provider>/<model> "
            "(for example from TrueForge Settings -> Models).",
            file=sys.stderr,
        )
        return 2

    base_url = os.environ.get("TRUEFORGE_BASE_URL", "http://localhost:8790").strip()
    token = os.environ.get("TRUEFORGE_TOKEN", "").strip() or None
    mcp_url = os.environ.get("ITC_MCP_URL", "http://127.0.0.1:8765/mcp").strip()

    try:
        action, agent_id = setup_agent(
            base_url=base_url,
            token=token,
            model_name=model_name,
            mcp_url=mcp_url,
        )
    except Exception as e:
        print(f"ERROR: failed to set up agent on {base_url}: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    print(f"{action} agent '{AGENT_NAME}' (id={agent_id}) with model={model_name}, mcp={mcp_url}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
