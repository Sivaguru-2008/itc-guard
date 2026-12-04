"""Phase 1 spike: a two-tool MCP server on http://127.0.0.1:8765/mcp.

count_entries   read-only
post_test_entry destructive; INSERT OR IGNORE on `key`, so a repeat posts nothing

APIs (see docs/PLATFORM_NOTES.md section 9):
- MCPServer, MCPServer.tool(annotations=...), MCPServer.run("streamable-http", ...):
  .venv/Lib/site-packages/mcp/server/mcpserver/server.py (mcp 2.3.0)
- ToolAnnotations(read_only_hint, destructive_hint, idempotent_hint):
  .venv/Lib/site-packages/mcp_types/_types.py (serialised as readOnlyHint / destructiveHint)
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from mcp.server import MCPServer
from mcp_types import ToolAnnotations

REPO = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("SPIKE_DB", REPO / "outputs" / "spike.db"))
HOST, PORT, PATH = "127.0.0.1", 8765, "/mcp"

mcp = MCPServer("itc-guard-spike", instructions="Phase 1 platform spike. Synthetic data only.")


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS entries (key TEXT PRIMARY KEY, note TEXT NOT NULL)")
    return conn


@mcp.tool(
    description="Count rows in the spike test ledger.",
    annotations=ToolAnnotations(read_only_hint=True),
)
def count_entries() -> str:
    with _connect() as conn:
        (count,) = conn.execute("SELECT COUNT(*) FROM entries").fetchone()
    return json.dumps({"count": count})


@mcp.tool(
    description="Post one test entry to the spike ledger. Idempotent on key: a repeat posts nothing.",
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True),
)
def post_test_entry(key: str, note: str) -> str:
    with _connect() as conn:
        cur = conn.execute("INSERT OR IGNORE INTO entries (key, note) VALUES (?, ?)", (key, note))
        if cur.rowcount == 1:
            return json.dumps({"status": "posted", "key": key})
        (existing,) = conn.execute("SELECT note FROM entries WHERE key = ?", (key,)).fetchone()
    return json.dumps({"status": "already posted", "key": key, "data": {"existing_note": existing}})


if __name__ == "__main__":
    print(f"itc-guard-spike MCP on http://{HOST}:{PORT}{PATH}  db={DB_PATH}", flush=True)
    mcp.run("streamable-http", host=HOST, port=PORT, streamable_http_path=PATH)
