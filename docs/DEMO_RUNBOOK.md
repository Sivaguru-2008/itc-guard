# ITC Guard — Finale Demo Runbook

## 1. Pre-Demo Checklist (`.\make.ps1 preflight`)

Run before stepping up to the projector:

```powershell
.\make.ps1 preflight
```

Every line should print `PASS`:
1. TrueForge server reachable (`http://localhost:8790`).
2. `ITC_MODEL` (`google-gemini/gemini-3-5-flash-lite`) answers a trivial turn.
3. MCP server (`itc-guard`) reachable at `http://127.0.0.1:8765/mcp` and registered in TrueForge.
4. `itc-guard` agent spec matches [`scripts/setup_agent.py`](../scripts/setup_agent.py) (`model`, `require_approval_for_tools`, instructions SHA-256).
5. `NODE_OPTIONS` / [`scripts/start_trueforge.ps1`](../scripts/start_trueforge.ps1) includes `--dns-result-order=ipv4first`.
6. Demo DB (`outputs/itc.db`) is clean (0 rows in `datasets`, `outbox`, `ledger`, `action_executions`).
7. `inputs/` is empty before loading judges' files.
8. Streamlit viewer (`http://localhost:8501`) is running.
9. `python -m itc_guard.audit verify` reports `OK`.
10. Git working tree is clean (`HEAD` clean / ready to tag).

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

1. **Idempotent load & saved confirmations:** `load_month` maps identical CSV bytes to the exact same `dataset_id`. Any `ask_user_question` confirmations already submitted in that dataset remain stored in `dataset_confirmations`, so `reconcile` restores `saved_confirmations` automatically without re-asking.
2. **No duplicate emails or ledger rows:** Every executed gated action is persisted atomically in `action_executions(action_id PK)` alongside `outbox` / `ledger`.
3. **No duplicate approval cards:** `reconcile` and `list_actions` mark every already-completed action with `"execution_status": "already_executed"` and list it in `already_executed_action_ids`. Per `instructions.v2.md`, the agent skips requesting approval again for those `action_id`s, executes only the remaining `pending` actions, runs `export_report`, and presents the final summary.
4. **Defence-in-depth fallback:** Even if an already-executed gated tool were ever invoked again, the MCP server returns `{"status": "already_executed", "result_ref": "..."}` and writes zero additional rows.
