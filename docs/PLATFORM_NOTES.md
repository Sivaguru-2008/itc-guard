# Platform notes (TrueForge + MCP Python SDK)

Read from source on 2026-12-04. Every call below was taken from the file named next to it; code that
uses a call cites this file and the original source in a comment.

- TrueForge docs: `refs/trueforge` at commit `7b47961` (shallow clone of `github.com/truefoundry/trueforge`).
- TrueForge server: `@truefoundry/trueforge` **0.188.0** on npm (run with `npx`).
- Python SDK: **`trueforge-sdk` 0.188.0** on PyPI (`pip install trueforge-sdk`, import `trueforge_sdk`).
  Source of the pip name: `docs/api/use-agent.mdx` → "Install and connect".
- MCP SDK: **`mcp` 2.3.0** on PyPI (installed source read in `.venv/Lib/site-packages/mcp`).

Paths `refs/...` are in the TrueForge clone; `site-packages/...` is the installed package in `.venv`.

---

## 1. Connect

```python
from trueforge_sdk import TrueForge
client = TrueForge(base_url="http://localhost:8790", timeout=600)  # token=... only with OIDC
```

- `docs/api/use-agent.mdx` → "Install and connect". `timeout=600` because SSE turns outlive the 60 s default.
- Local mode has no login, so no token (`docs/api/use-agent.mdx` → "Install and connect", paragraph after the code).

## 2. Register the MCP server (API — no UI step needed)

```python
from trueforge_sdk import RemoteMcpServerManifest
client.settings.mcp_servers.create_or_update(
    manifest=RemoteMcpServerManifest(name="itc-guard", description="...", type="remote",
                                     url="http://127.0.0.1:8765/mcp"))   # auth omitted = no auth
client.mcp_servers.list_tools(name="itc-guard")   # tools/list as TrueForge sees it
```

- `refs/trueforge/python/trueforge_sdk/reference.md` → "Settings McpServers" → `create_or_update`
  ("Create or replace by `name`") — idempotent, so it is safe to run every time.
- `site-packages/trueforge_sdk/types/remote_mcp_server_manifest.py` (`auth` optional, `type="remote"`, `url`).
- `refs/trueforge/python/trueforge_sdk/reference.md` → `client.mcp_servers.list_tools`.
- `docs/mcp-servers.mdx` only documents the UI path (**Settings → Connectors → Add MCP Server**);
  the API path above is not mentioned there.
- Localhost is blocked by the outbound URL guard unless allow-listed:
  `OUTBOUND_URL_ALLOWED_HOSTS` is a **JSON string array** (`refs/trueforge/packages/trueforge/src/config.ts`,
  `OUTBOUND_URL_ALLOWED_HOSTS: parseJsonStringArrayEnv`; also `packages/trueforge/.env.example` → "MCP knobs").

## 3. Create an agent (with MCP server + `require_approval_for_tools`)

```python
manifest = {
  "model": {"type": "fixed", "name": "<provider-account>/<model>"},
  "instructions": "...",
  "mcp_servers": [{
      "name": "itc-guard",
      "enable_tools": ["@all"],
      "require_approval_for_tools": ["send_vendor_email", "post_journal_entry"],  # literal names
      "preload": True,
  }],
  "config": {
      "generative_ui": {"enabled": True}, "ask_user_questions": {"enabled": True},
      "dynamic_sub_agents": {"enabled": False}, "sandbox": {"enabled": False},
      "memory": {"enabled": False}, "iteration_limit": 30,
  },
}
client.agents.create(name="itc-guard", description="...", manifest=manifest)   # 409 if name exists
client.agents.update(agent_id=..., manifest=manifest, description="...")       # replace by id
client.agents.list(agent_name="itc-guard")                                     # substring filter
```

- `docs/create-agent/overview.mdx` → "Create an agent via the API" → "Save and run an agent" (create, 409 on
  duplicate name) and the table of `agents.*` methods (update replaces the manifest; name immutable).
- `docs/create-agent/overview.mdx` → "The full agent spec", "`mcp_servers`" table, "`config`" table.
- `docs/create-agent/overview.mdx` → "Tool approval" note: `@write`/`@destructive` only match tools the
  server labels — **list gated tools by name**. Label rules confirmed in
  `refs/trueforge/packages/trueforge-core/src/core/mcp/toolSelectors.ts` (`@read-only` = `readOnlyHint === true`,
  `@write` = `readOnlyHint === false` and not destructive, `@destructive` = `destructiveHint === true`).
- `agents.list(agent_name=...)` is a case-insensitive **substring** filter
  (`site-packages/trueforge_sdk/agents/client.py`, `list`), so idempotent setup must match the exact name.
- Model names: `client.models.list()` returns the configured models (`site-packages/trueforge_sdk/models/client.py`).
  The FQN is `provider/model` (`docs/create-agent/overview.mdx` → "`model`").

## 4. Open a session

```python
session = client.sessions.create(agent={"name": "itc-guard"})
session_id = session.data.id
```

- `docs/api/use-agent.mdx` → "Sessions" → "Open a session".

## 5. Stream a turn

```python
from trueforge_sdk.events import is_event_delta, merge_event_delta
with client.sessions.create_turn_stream(
        session_id=session_id,
        input=[{"type": "user.message", "content": "..."}]) as stream:
    for event in stream:          # yields parsed payloads
        ...                       # keep an id-keyed index; merge deltas into their model.message
        if event.type == "turn.update" and event.state.status == "paused":
            break                 # see 6/7: subscribe, send, read
```

- `docs/api/use-agent.mdx` → "Turns" → "Create and stream a turn".
- Iterating a `Stream` yields `.data` payloads; `.with_metadata()` yields wrappers
  (`site-packages/trueforge_sdk/core/stream.py`, class `Stream`).
- Event types and fields: `docs/api/use-agent.mdx` → "Turn events reference".

## 6. Detect an approval-required event, then allow / deny

Detect: `event.type == "tool.approval_required"`; `event.tool_calls` is a list of `{id, source_event_id}`.
The tool name and arguments are on the indexed `model.message` with that `source_event_id`
(`tool_calls[i].tool_info` is `{type: "mcp", server_name, name}` when preloaded, or a
`truefoundry-system` `call_tool` whose arguments carry `mcp_server` / `tool_name` when deferred).
The turn then emits `turn.update` with `state.status == "paused"`.

Answer (subscribe **first**, then send, then read the subscription):

```python
with client.sessions.subscribe_to_turn(session_id=session_id, turn_id=turn_id,
                                       after_event_id=last_event_id,
                                       request_options={"timeout": 600}) as resume:
    client.sessions.create_turn_events(session_id=session_id, turn_id=turn_id, events=[{
        "type": "user.tool_approval", "thread_id": pending.thread_id, "tool_call_id": ref.id,
        "approval": {"status": "allow"}}])        # or {"status": "deny", "reason": "..."}
    for event in resume: ...
```

- `docs/api/use-agent.mdx` → "Handle pauses" (subscribe → send → read) and "Tool approvals" (Python tab).
- `docs/api/use-agent.mdx` → "Approve a tool until an expiry" (preloaded vs deferred `tool_info`).
- `docs/api/use-agent.mdx` → "Turn events reference" → `tool.approval_required`, `user.tool_approval`.

## 7. Detect ask-user questions and answer them

Detect: `event.type == "tool.response_required"`; the pending call's `tool_info` is
`{type: "truefoundry-system", name: "ask_user_question"}` and its `function.arguments` JSON carries
`question` and `options`. Answer on the same turn (subscribe, send, read):

```python
{"type": "user.tool_response", "thread_id": pending.thread_id, "tool_call_id": ref.id,
 "content": "<chosen option or free text>"}
```

- `docs/api/use-agent.mdx` → "Handle pauses" → "Agent questions" (Python tab).
- `docs/api/use-agent.mdx` → "Turn events reference" → `tool.response_required`, `user.tool_response`.
- Enabled by `config.ask_user_questions.enabled` (`docs/create-agent/overview.mdx` → "`config`").

## 8. Read token usage and cost

- Per turn: `turn.done` → `state.metrics` with `total_input_tokens`, `total_output_tokens`, `total_tokens`,
  `total_cache_read_tokens`, `total_cache_write_tokens`, `total_reasoning_tokens`, `total_cost_in_usd`.
  `docs/api/use-agent.mdx` → "Turn events reference" → `turn.done`;
  fields in `site-packages/trueforge_sdk/types/turn_metrics.py`.
- While paused: `turn.update` (`status: paused`) carries `metrics` for the turn so far
  (`docs/api/use-agent.mdx` → `turn.update`).
- Per model call: `model.message.usage` (`input_tokens`, `output_tokens`, `input_tokens_breakdown`)
  (`docs/api/use-agent.mdx` → `model.message`).
- In the UI: **Sessions** shows tokens, duration and tool calls per session and per turn (`docs/sessions.mdx`).

## 9. MCP Python SDK (`mcp` 2.3.0) — streamable-HTTP server with annotations

```python
from mcp.server import MCPServer            # 2.x name; 1.x was mcp.server.fastmcp.FastMCP
from mcp_types import ToolAnnotations       # fields are snake_case, serialised camelCase
mcp = MCPServer("itc-guard")
@mcp.tool(annotations=ToolAnnotations(read_only_hint=True))
def count_entries() -> str: ...
mcp.run("streamable-http", host="127.0.0.1", port=8765, streamable_http_path="/mcp")
```

- `site-packages/mcp/server/__init__.py` exports `MCPServer`.
- `site-packages/mcp/server/mcpserver/server.py`: `MCPServer.__init__`, `MCPServer.tool(name, title,
  description, annotations, ...)`, `MCPServer.run(transport="streamable-http", host=, port=,
  streamable_http_path=, ...)`, `run_streamable_http_async` (defaults host `127.0.0.1`, path `/mcp`, uvicorn).
- `site-packages/mcp_types/_types.py`: `class ToolAnnotations(MCPModel)` with `read_only_hint`,
  `destructive_hint`, `idempotent_hint`, `open_world_hint`; `MCPModel` uses `alias_generator=to_camel`,
  so on the wire they are `readOnlyHint`, `destructiveHint` — the keys TrueForge reads.
  `server.py` imports it as `from mcp_types import ToolAnnotations` (top of file).

## 10. Running TrueForge locally

- `npx @truefoundry/trueforge@latest`, UI and API on `http://localhost:8790` (`docs/quickstart.mdx` →
  "npx (Local)"); SQLite data under `%LOCALAPPDATA%\trueforge\Data\db\db.sqlite`
  (`packages/trueforge/.env.example` → `SQLITE_PATH`).
- `PORT` / `--port` and `SQLITE_PATH` env vars (`docs/quickstart.mdx` → FAQ).
- Turn hard limit: `SERVER_EXECUTION_TIMEOUT_SECONDS`, default 600 (`packages/trueforge/.env.example`).
- Model provider keys are configured in **Settings → Models** (`docs/create-agent/overview.mdx` → "Model").

## 11. Gotchas confirmed by the Phase 1 spike

- **`iteration_limit` is per running phase, not per turn.** Every pause resets the counter
  (`refs/trueforge/packages/trueforge-core/src/agent-session/TurnHandle.ts` calls
  `orchestrator.resetRunningPhaseMetrics()` on `paused`, which sets `AgentThread.iterations = 0` in
  `src/core/runtime/AgentThread.ts`). A model that calls a gated tool on every step loops for as long
  as approvals keep coming (seen: 157 approval pauses in one turn with `iteration_limit: 10`).
  Docs say "Max agent-loop iterations per turn" (`docs/create-agent/overview.mdx` → "`config`").
  Our client must cap approvals and pauses per turn itself.
- **Token metrics do survive pauses.** `turn.done.state.metrics` equalled the sum of every
  `model.message.usage` in the turn, across an approval pause. `total_cost_in_usd` is `None` for
  providers with no pricing (Ollama).
- **Tool results can arrive double-encoded.** `mcp` 2.3 auto-detects structured output: a tool
  annotated `-> str` gets `outputSchema {result: string}` and returns
  `structuredContent: {"result": "<text>"}`; TrueForge passes that structured form to the model, so a
  JSON string comes back as `{"result":"{\"status\": ...}"}`. Return real structured data (or turn
  structured output off) to keep outputs compact.
- **Python `subscribe_to_turn` is lazy.** The HTTP request is sent on first iteration
  (`site-packages/trueforge_sdk/core/stream.py`), so "subscribe before you send" in the Python
  example only works because `after_event_id` replays what was missed.
- `agents.list(agent_name=...)` is a substring match; idempotent setup must compare exact names.
- First call to a cold local model can hit `Headers Timeout Error` (model provider headers timeout,
  `MODEL_HTTP_HEADERS_TIMEOUT_MS`, default 120000 ms); warm the model first.
