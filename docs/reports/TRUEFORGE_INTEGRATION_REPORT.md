# ITC Guard — TrueForge & MCP Integration Report (Phase 6 + Phase 4/7 Remediation)

**Test Suites:** [`tests/test_mcp_integration.py`](../../tests/test_mcp_integration.py), [`tests/test_server.py`](../../tests/test_server.py), [`tests/test_setup_agent.py`](../../tests/test_setup_agent.py), [`tests/test_preflight.py`](../../tests/test_preflight.py), [`tests/test_runner_rate_limit.py`](../../tests/test_runner_rate_limit.py)

---

## 1. Live TrueForge Environment & Blockers

- **Live Multi-Turn LLM Execution Status:** **BLOCKED** (LLM/TrueForge API credits unavailable; zero LLM calls executed during the remediation sprint).
- **Tool Annotation & Contract Alignment (Phase 4 Remediated):**
  - Verified in [`test_phase4_mcp_tool_annotations_match_runtime_behavior`](../../tests/test_mcp_integration.py):
    - `load_month` & `reconcile`: `read_only_hint=False, destructive_hint=False, idempotent_hint=True` (corrected from prior `read_only_hint=True` since both persist dataset/confirmation state in SQLite).
    - `list_actions`, `list_items`, `explain_item`: `read_only_hint=True, destructive_hint=False, idempotent_hint=True`.
    - `export_report`: `read_only_hint=False, destructive_hint=False, idempotent_hint=True`.
    - `send_vendor_email`, `post_journal_entry`: `read_only_hint=False, destructive_hint=True, idempotent_hint=True`.
- **Static Configuration & Preflight Hardening (Phase 7 Remediated):**
  - `scripts/setup_agent.py` now validates `ITC_MODEL` `<provider>/<model>` syntax, URL schemes, and `agent/instructions.md` locally (`--validate-only`).
  - `scripts/preflight.py` adds `--local` (non-LLM mode) and `--json` output, never prints `TRUEFORGE_TOKEN`, checks live TrueForge agent/MCP alignment *when `:8790` is reachable*, verifies `start_trueforge.ps1` `OUTBOUND_URL_ALLOWED_HOSTS` + `ipv4first`, and explicitly reports skipped LLM turns as **`SKIP`** (never `PASS`).

---

## 2. Verification Matrix (Points 1–15)

| # | Requirement | Offline MCP / Harness Result | Live TrueForge Result |
|---|---|---|---|
| 1–4 | Workflow, tool selection, argument schemas, structured dict returns | **PASS** | **BLOCKED** (no credits) |
| 5–7 | No invented tool output / deterministic arithmetic / one-message completion | Verified in `instructions.md` & engine | **BLOCKED** |
| 8 | Final report agrees with backend oracle | **PASS** (`₹0.00` discrepancy across 19 gold + 30 blind) | **BLOCKED** |
| 9–11 | `require_approval_for_tools` + rejection safety + idempotent single execution | **PASS** (offline MCP + `setup_agent` manifest) | **BLOCKED** |
| 12 | Structured error handling (`unknown_dataset`, `invalid_confirmation`, `reset_rejected`, etc.) | **PASS** | **BLOCKED** |
| 13–15 | Rate-limit parsing, recovery without repeats (`P1-7` fixed), honest error reporting | **PASS** (`test_runner_rate_limit.py`, `test_recovery.py`) | **BLOCKED** |
