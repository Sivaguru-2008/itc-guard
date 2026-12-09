# ITC Guard — Finale Demo Runbook

## 1. Pre-Demo Checklist (`.\make.ps1 preflight` & `.\make.ps1 qa-local`)

Run offline local verification (zero LLM calls, isolated temp DBs) anytime:

```powershell
.\make.ps1 qa-local
.\make.ps1 preflight --local
```

Run full morning-of-demo verification before stepping up to the projector:

```powershell
.\make.ps1 preflight
```

Every line should print `PASS` (note: `--skip-llm` / `--local` prints `SKIP` for untested LLM turns, never `PASS`):
1. Static configuration & environment (`TRUEFORGE_BASE_URL`, `ITC_MCP_URL`, `<provider>/<model>`, `instructions.md`).
2. TrueForge server reachable (`http://localhost:8790`).
3. `ITC_MODEL` answers a trivial turn.
4. MCP server (`itc-guard`) reachable at `http://127.0.0.1:8765/mcp` and registered in TrueForge.
5. `itc-guard` agent spec matches [`scripts/setup_agent.py`](../scripts/setup_agent.py) (`model`, `require_approval_for_tools`, instructions SHA-256).
6. [`scripts/start_trueforge.ps1`](../scripts/start_trueforge.ps1) includes `OUTBOUND_URL_ALLOWED_HOSTS` and `--dns-result-order=ipv4first`.
7. Demo DB (`outputs/itc.db`) and sibling `outputs/itc.db.audit_checkpoint.json` are clean (0 business rows).
8. `inputs/` is empty before loading judges' files.
9. Streamlit viewer (`http://localhost:8501`) is running.
10. `python -m itc_guard.audit verify` reports `OK` (with verified external checkpoint).
11. Git working tree is clean (`HEAD` clean / ready to tag).

---

## 2. Live Execution Rules (One-Message Flow)

- Copy the two input CSVs into `inputs/` (`purchase_register.csv`, `gstr2b.csv`).
- Open TrueForge (`http://localhost:8790`), select agent `itc-guard`, and send **only one message** (from [`agent/standard_instruction.txt`](../agent/standard_instruction.txt)):
  ```text
  Reconcile purchase_register.csv against gstr2b.csv for this month.
  ```
- Answer any `ask_user_question` prompts (`PR-*` probable/ambiguous matches) via the interactive buttons.
- Click **Approve once** (or **Deny** via `More approval options`) on each gated write card (`send_vendor_email` / `post_journal_entry`). Do not send extra chat follow-ups.

---

## 3. Interruption & Turn-Error Recovery Protocol

**Rule: On any mid-turn error, network timeout, HTTP 429, browser disconnect, or accidental cancel — simply retype (re-send) the standard instruction:**

```text
Reconcile purchase_register.csv against gstr2b.csv for this month.
```

You can re-send it either in the **same session** or in a **new session**. What happens under the hood:

1. **Idempotent load & saved confirmations:** `load_month` hashes both `(filenames, bytes)` into `dataset_id`. Any `ask_user_question` confirmations already submitted in that dataset remain stored in `dataset_confirmations`, and omitting `confirmations` or passing `confirmations=[]` restores `saved_confirmations` automatically without erasing them (clearing saved decisions requires explicit `reset_confirmations=True` before any gated write executes).
2. **No duplicate emails or ledger rows:** Every executed gated action is persisted atomically in `action_executions(action_id PK)` alongside `outbox`/`ledger` and `audit` inside a single SQLite transaction, anchored by `itc.db.audit_checkpoint.json`.
3. **No duplicate approval cards:** `reconcile` and `list_actions` mark every already-completed action with `"execution_status": "already_executed"` and list it in `already_executed_action_ids`. Per [`agent/instructions.md`](../agent/instructions.md), the agent skips requesting approval again for those `action_id`s, executes only the remaining `pending` actions, runs `export_report`, and presents the final summary.
4. **Defence-in-depth fallback:** Even if an already-executed gated tool were ever invoked again, the MCP server returns `{"status": "already_executed", "result_ref": "..."}` and writes zero additional rows.

---

## 4. Specific Fault Recovery Playbook (Verified Live in Part 6)

| Fault | Presenter Action | Expected Outcome |
|---|---|---|
| **(a) MCP server crashes / is killed mid-turn** | Restart the MCP server (`.\make.ps1 serve`), then re-send the exact standard instruction in the **same session** (or a new session). | Resumes cleanly; `already_executed` actions are skipped with 0 duplicate writes (`PASS`). |
| **(b) TrueForge crashes / restarts mid-turn** | Restart TrueForge (`.\scripts\start_trueforge.ps1`; if `npx` hits `npm ECOMPROMISED`, run the cached `node .../dist/cli.js` with `OUTBOUND_URL_ALLOWED_HOSTS` and `--dns-result-order=ipv4first`), open a **new session**, and re-send the standard instruction. | Resumes from SQLite state with 0 duplicate writes and `already_executed` reported (`PASS`). |
| **(c) Judge denies every approval card** | Click **Deny** (`More approval options` → Deny) on each approval card. Do not send follow-up chat messages. | Agent finishes the turn cleanly, exports `report.json`/`report.md`, and lists every pending/denied action on screen (`PASS`, 0 outbox/ledger rows). |
| **(d) Same instruction retyped after approvals already completed** | Re-send the standard instruction in the same or a new session. | Agent sees `execution_status == "already_executed"`, shows **0 second approval cards**, exports report, and writes 0 duplicate rows (`PASS`). |
| **(e) Gateway or MCP tool stalls (40 s+ latency)** | Wait up to ~60 s for the turn to complete (TrueForge SDK/SSE `timeout=600` survives 40 s stalls). If the turn aborts with a gateway timeout error, wait 5 s and re-send the standard instruction in the same or a new session. | Either completes directly after the stall or recovers cleanly on re-send with 0 duplicate writes (`PASS`). |
