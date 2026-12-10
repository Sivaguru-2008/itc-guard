# Phase 8 cold-start proof (2026-12-10T14:52:07)

Fresh clone of e861687 into %TEMP%\itc-guard-cold; every npm cache key for @truefoundry/trueforge removed first (npm cache ls -> 0 keys).
npm ci --ignore-scripts --prefix tools/trueforge: added 371 packages in 68 s; installed 0.189.0.
Services started cold from the clone (scripts\start_trueforge.ps1, python -m itc_guard.server), then register_gateway.py, setup_agent.py, .\make.ps1 demo-reset, preflight:

First attempt without --ignore-scripts failed: npm ci ran node-gyp for better-sqlite3 13.2.0 (no Visual Studio). Fixed in e861687.

~~~
PASS | Static config & env | base=http://localhost:8790, mcp=http://127.0.0.1:8765/mcp, model=tfy-gateway/gpt-6-luna, token=empty(local), instr_sha=f0c3c41554ea
PASS | MCP contract (in-process) | 8 tools verified in-process with matching ToolAnnotations
PASS | TrueForge up | HTTP 200 at http://localhost:8790
PASS | TrueForge version pinned | running 0.189.0, pinned 0.189.0 (tools/trueforge)
PASS | ITC_MODEL trivial turn | tfy-gateway/gpt-6-luna -> done
PASS | Gateway latency OK | trivial turn 12.07s (limit 20s)
PASS | MCP server up & registered | 8 tools at http://127.0.0.1:8765/mcp; registered=http://127.0.0.1:8765/mcp
PASS | Agent spec matches setup_agent | model=tfy-gateway/gpt-6-luna (expected=tfy-gateway/gpt-6-luna), approvals=['send_vendor_email', 'post_journal_entry'], instr_sha=f0c3c41554ea (local=f0c3c41554ea), iter=30
PASS | Launcher node+ipv4first, no npx | env_ipv4=no, script_ipv4=yes, allowlist=yes, npx=no
PASS | Demo DB clean | datasets=0, outbox=0, ledger=0, executions=0
PASS | inputs/ empty | judge_a=0 entries, judge_b=0 entries; 0 loose files
PASS | Viewer up | HTTP 200 at http://localhost:8501
PASS | Audit verify OK | OK: 1 audit row(s) verified (checkpoint seq=1) (rows=1)
PASS | Git clean & tagged-ready | HEAD=e861687 tagged-ready (no tag yet)
~~~
