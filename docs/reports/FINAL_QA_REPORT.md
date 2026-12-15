# ITC Guard — Final QA & Finale Readiness Report

**Auditor:** Independent Principal QA Engineer & Remediation Lead  
**Date:** 2026-12-07  
**Baseline & Remediation Verification:** All non-LLM automated checks verified via `.\make.ps1 qa-local` (**13 / 13 PASS**, `outputs/runs/qa-local-latest.json`).

---

## 1. Executive Summary

- **Local Non-LLM Verdict:** **PASS (`13 / 13` checks, `434 / 434` pytest tests passing)**
- **Live TrueForge / LLM Verdict:** **BLOCKED** (LLM / TrueForge API credits unavailable; zero live LLM turns executed during the remediation sprint).
- **Overall Release Readiness Verdict:** **CONDITIONALLY LOCAL READY** (for complete pre-credits status and morning-of-demo workspace cleanup steps, see [`FINAL_PRE_CREDITS_REPORT.md`](FINAL_PRE_CREDITS_REPORT.md)).
- **Summary of Sprint Remediations Completed:**
  1. **`P1-7` Recovery Overwrite Fixed:** `confirmations=None` and `confirmations=[]` now reuse persisted `dataset_confirmations` across `reconcile`, `list_actions`, `list_items`, and `export_report`; clearing requires explicit `reset_confirmations=True` (`confirm_reset=True`), blocked after gated writes execute.
  2. **Metamorphic Exceptions Resolved:** Conflicting duplicates on books and GSTR-2B now select primary rows deterministically (`(tax, taxable_value, ..., row)`) across 25 row permutations while preserving `file:row` refs and flagging conflicts; `dataset_id_for_bytes` hashes length-framed filenames + bytes so identical CSVs under different filenames keep accurate refs; single-month-pair restriction & 500-row cap documented and tested.
  3. **`P1-6` Audit Integrity Hardened:** Single-transaction `outbox`/`ledger` + `action_executions` + `audit` commits, read-only `verify_chain`, sequence-gap detection, executed-vs-audited cross-check, and atomic external `.audit_checkpoint.json` digest verification.
  4. **MCP ToolAnnotations & Phase 6 Edge Hardening:** Corrected `load_month` and `reconcile` to `read_only_hint=False`; added extreme-decimal overflow handling (`InvalidOperation` -> `CellError` -> `INVALID_ROW`) in `itc_guard/normalise.py`; expanded security, replay, and DB-interruption tests.
  5. **Financial Rules Review & Repeatable `qa-local` + Non-LLM `preflight`:** Created [`FINANCIAL_RULES_REVIEW.md`](FINANCIAL_RULES_REVIEW.md), hardened `scripts/setup_agent.py` & `scripts/preflight.py --local --json` (reporting skipped LLM turns as `SKIP`, never `PASS`), and added `.\make.ps1 qa-local` using strictly isolated temporary DBs (`outputs/itc.db` never mutated).

---

## 2. Automated Verification Summary (`.\make.ps1 qa-local`)

| # | Check | Status | Tests / Outcome | Evidence / Report |
|---|---|---|---:|---|
| 1 | Gold 19-case suite | **PASS** | `47 / 47` (`1.33s`) | [`tests/test_cases.py`](../../tests/test_cases.py) |
| 2 | Core unit, rules, server, timing, agent & preflight tests | **PASS** | `250 / 250` (`27.00s`) | [`tests/test_server.py`](../../tests/test_server.py), [`tests/test_preflight.py`](../../tests/test_preflight.py) |
| 3 | Independent Financial Oracle verification | **PASS** | `36 / 36` (`1.41s`) | [`FINANCIAL_CORRECTNESS_REPORT.md`](FINANCIAL_CORRECTNESS_REPORT.md) |
| 4 | Synthetic generation & generated suite | **PASS** | `11 / 11` (`1.80s`) | [`GENERATION_REPORT.md`](GENERATION_REPORT.md) |
| 5 | Adversarial edge-case suite | **PASS** | `16 / 16` (`0.97s`) | [`EDGE_CASE_REPORT.md`](EDGE_CASE_REPORT.md) |
| 6 | Metamorphic invariant suite (incl. 25 permutations) | **PASS** | `10 / 10` (`2.50s`) | [`METAMORPHIC_TEST_REPORT.md`](METAMORPHIC_TEST_REPORT.md) |
| 7 | Offline MCP integration & ToolAnnotations suite | **PASS** | `6 / 6` (`7.24s`) | [`TRUEFORGE_INTEGRATION_REPORT.md`](TRUEFORGE_INTEGRATION_REPORT.md) |
| 8 | Audit integrity & external checkpoint suite | **PASS** | `7 / 7` (`1.78s`) | [`tests/test_audit_integrity.py`](../../tests/test_audit_integrity.py) |
| 9 | Crash recovery & `P1-7` reset suite | **PASS** | `3 / 3` (`8.28s`) | [`RECOVERY_TEST_REPORT.md`](RECOVERY_TEST_REPORT.md) |
| 10 | Security, safety, concurrency & extremes suite | **PASS** | `18 / 18` (`13.88s`) | [`SECURITY_AND_SAFETY_REPORT.md`](SECURITY_AND_SAFETY_REPORT.md) |
| 11 | Blind held-out 30-case MCP suite | **PASS** | `30 / 30` (`33.59s`) | [`BLIND_EVALUATION_REPORT.md`](BLIND_EVALUATION_REPORT.md) |
| 12 | Ruff lint & format gate (`check` + `format --check`) | **PASS** | `42` files clean (`0.19s`) | [`pyproject.toml`](../../pyproject.toml) |
| 13 | Non-LLM preflight (`--local --json`, isolated DB/inputs) | **PASS** | `PASS` (`10.25s`) | [`scripts/preflight.py`](../../scripts/preflight.py) |
| — | **Live TrueForge multi-turn & recovery runs** | **BLOCKED** | **0 executed** | Blocked by unavailable LLM/TrueForge credits |

---

## 3. Defects Fixed Across Audit + Remediation Sprint

| ID | Description | Fix Location | Verification |
|---|---|---|---|
| `P1-1` | `explain_item` ignored saved confirmations | `itc_guard/server.py` | `test_p1_1_explain_item_uses_saved_confirmations` |
| `P1-2` | Unhandled `KeyError` on malformed `confirmations` dict | `itc_guard/engine.py` | `test_p1_2_malformed_confirmation_dict_missing_keys_returns_error` |
| `P1-4` | Header `"Taxable Value Rs."` triggered `missing_column` | `itc_guard/validate.py` | `test_19b_header_variation_taxable_value_rs_dot` |
| `P1-5` | Malformed commas `"1,2,3"` parsed as numbers | `itc_guard/normalise.py` | `test_b03_malformed_commas_rejected` |
| `P1-6` | Audit tail truncation/wipe undetected & 2nd-tx audit commit | `itc_guard/audit.py`, `itc_guard/store.py` | `tests/test_audit_integrity.py` (`7/7` PASS) |
| `P1-7` | `confirmations=[]` overwrote saved confirmations | `itc_guard/server.py`, `itc_guard/store.py` | `test_p1_7_confirmations_recovery_and_explicit_reset_semantics` |
| `P1-9` | Leading `\t` / `\r` CSV formula prefixes unescaped | `itc_guard/normalise.py` | `test_csv_formula_injection_tab_prefix_probe` |
| Phase 2 (M1/M2) | Conflicting dup row-order variance & filename/bytes `dataset_id` collision | `itc_guard/rules.py`, `itc_guard/store.py` | `tests/test_metamorphic.py` (`10/10` PASS) |
| Phase 4 | `load_month` / `reconcile` `ToolAnnotations` `read_only_hint` inaccurate | `itc_guard/server.py` | `test_phase4_mcp_tool_annotations_match_runtime_behavior` |
| Phase 6 | Extreme `>28`-digit decimal caused unhandled `InvalidOperation` crash | `itc_guard/normalise.py` | `test_phase6_numeric_extremes_long_fields_cross_dataset_and_db_interruption` |
