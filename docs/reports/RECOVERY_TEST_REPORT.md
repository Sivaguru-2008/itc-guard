# ITC Guard — Crash Recovery & State Consistency Report (Phase 8 + Phase 1 Remediation)

**Test Suites:** [`tests/test_recovery.py`](../../tests/test_recovery.py) + [`tests/test_audit_integrity.py`](../../tests/test_audit_integrity.py)  
**Live LLM Recovery (`--interrupt-after-first-action`):** **BLOCKED** (TrueForge / Gemini credits unavailable in remediation sprint).

---

## Recovery Matrix across Interruption Stages

| Interruption Stage | Test Coverage | Observed State & Recovery Outcome | Verdict |
|---|---|---|---|
| After input parsing (`load_month`) | `test_recovery_after_parse_reconcile_confirm_and_partial_execution` | Reloading identical `(filenames, bytes)` yields identical `dataset_id`; `reconcile` proceeds cleanly without manual DB edits | **PASS** |
| After reconciliation (`reconcile`) | `test_recovery_after_parse_...` | Re-calling `reconcile` is pure and deterministic | **PASS** |
| After saving confirmations | `test_recovery_after_parse_...` | New MCP server + new session calling `reconcile(dataset_id)` restores `saved_confirmations` automatically (`needs_user == []`) | **PASS** |
| **`P1-7` Recovery with `confirmations=None` or `confirmations=[]`** | `test_p1_7_confirmations_recovery_and_explicit_reset_semantics` | Both `confirmations=None` and `confirmations=[]` reuse persisted `dataset_confirmations` across `reconcile`, `list_actions`, `list_items`, and `export_report`. Explicit clearing requires `reset_confirmations=True` + `confirm_reset=True`, which rejects non-empty `confirmations` and rejects resets after gated execution. | **PASS (Remediated)** |
| **Mid-execution crash** (between `outbox`/`ledger` insert and `action_executions` / `audit` insert) | `test_crash_during_execution_rolls_back_and_allows_clean_retry` | Single `BEGIN IMMEDIATE` transaction covers `outbox`/`ledger` + `action_executions` + `audit`; crash triggers full `ROLLBACK` (`0` rows written) and clean retry | **PASS** |
| **Crash after commit before external audit checkpoint write** | `test_crash_during_checkpoint_update_and_db_rollback_consistency` | Next DB write reconciles checkpoint cleanly; missing/stale checkpoint is caught immediately by `verify_chain` | **PASS (Remediated)** |
| **Between action 1 and action 2** (partial execution + server restart) | `test_recovery_after_parse_...` | Resumed `reconcile` marks action 0 as `already_executed`; re-calling action 0 returns `already_executed` with 0 duplicate writes; remaining 2 execute cleanly | **PASS** |
| After `export_report` before final response | `test_recovery_after_parse_...` | All 3 actions marked `already_executed`; `outbox=2`, `ledger=1`, `action_executions=3`; `verify_chain` = `OK` | **PASS** |
| Live TrueForge `--interrupt-after-first-action` (same-session & new-session) | Live TrueForge (`http://localhost:8790`) | Cannot execute until TrueForge/LLM credits are available | **BLOCKED** |
