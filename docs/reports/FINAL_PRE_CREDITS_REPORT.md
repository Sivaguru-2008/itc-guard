# ITC Guard — Final Pre-Credits Release Readiness Report

**Date:** 2026-12-07  
**Verdict:** **CONDITIONALLY LOCAL READY**

> All deterministic reconciliation logic, MCP contracts, SQLite persistence, crash recovery, audit checkpoint integrity, security hardening, and non-LLM local QA automation (`.\make.ps1 qa-local`) pass **13 / 13 checks (`434 / 434` pytest checks)**. Live TrueForge / Gemini multi-turn execution remains **BLOCKED** pending API credits (0 LLM calls executed in this sprint).

---

## 1. Summary of Defects Fixed & Hardening Completed

| ID / Area | Root Cause | Remediation | Files Modified | Regression Evidence |
|---|---|---|---|---|
| **`P1-7` Recovery Overwrite** | Calling `reconcile(..., confirmations=[])` overwrote persisted `dataset_confirmations`. | `None` and `[]` now reuse saved confirmations in `reconcile`, `list_actions`, `list_items`, and `export_report`. Non-empty lists validate & persist; clearing requires explicit `reconcile(..., reset_confirmations=True)` (`store.clear_confirmations(..., confirm_reset=True)`), blocked once gated writes execute. | `itc_guard/store.py`, `itc_guard/server.py` | [`tests/test_recovery.py`](../../tests/test_recovery.py) (`test_p1_7_confirmations_recovery_and_explicit_reset_semantics`) |
| **Metamorphic: Row-Order Duplicates** | Conflicting duplicates sharing `(gstin, invoice_no)` with different tax/amounts chose primary by CSV row order. | Deterministic smallest `(tax, taxable_value, igst, cgst, sgst, cess, invoice_date, row)` primary selection for both books and 2B (`rules.py`, aligned in `tests/oracle/oracle.py`), preserving original `file:row` refs and flagging `"conflicting values vs ..."` in `reason`. | `itc_guard/rules.py`, `tests/oracle/oracle.py` | [`tests/test_metamorphic.py`](../../tests/test_metamorphic.py) (`25` random permutations) |
| **Metamorphic: File vs Content Identity** | `dataset_id_for_bytes` hashed file bytes only, losing distinct filenames when identical CSVs were renamed. | `dataset_id_for_bytes` now hashes length-framed `(register_file, gstr2b_file, register_bytes, gstr2b_bytes)` so identical bytes under different filenames produce distinct `dataset_id`s and accurate `file:row` refs while remaining idempotent on exact reloads. | `itc_guard/store.py`, `itc_guard/server.py` | `test_m2b_identical_bytes_different_filenames_distinct_dataset_id_and_correct_refs` |
| **Metamorphic: Single-Month Restriction** | Cross-batch splitting breaks matching without warning. | Documented single buyer GSTIN / single month (`<= 500` rows, no batch splitting) in `load_month` MCP tool description & verified `too_many_rows` enforcement. | `itc_guard/server.py`, [`METAMORPHIC_TEST_REPORT.md`](METAMORPHIC_TEST_REPORT.md) | `test_m8_batch_splitting_not_supported_and_breaks_cross_batch_matching` |
| **`P1-6` Audit Integrity & Atomic Tx** | `verify_chain` could not detect tail deletion or table wipe, and audit rows committed in a separate tx after `outbox`/`ledger`. | Single `BEGIN IMMEDIATE` tx for `outbox`/`ledger` + `action_executions` + `audit`; external atomic `<db>.audit_checkpoint.json` (`.tmp` + `fsync` + `os.replace`) storing `schema_version`, `last_seq`, `last_hash`, `dataset_id`, `ts`, `checkpoint_digest`; read-only SQLite URI verification with table-missing check, sequence-gap check, and `action_executions` cross-check. | `itc_guard/audit.py`, `itc_guard/store.py` | [`tests/test_audit_integrity.py`](../../tests/test_audit_integrity.py) (`7/7` PASS) |
| **Phase 4 MCP `ToolAnnotations`** | `load_month` and `reconcile` were annotated `read_only_hint=True` despite writing SQLite tables. | Corrected `load_month` & `reconcile` to `read_only_hint=False, destructive_hint=False, idempotent_hint=True`; verified all 8 tools' metadata against actual DB/FS side effects. | `itc_guard/server.py` | `test_phase4_mcp_tool_annotations_match_runtime_behavior` |
| **Phase 6 Extreme Numeric Overflow** | Adversarial 100-digit numbers (`>28`-digit default Decimal prec) raised unhandled `InvalidOperation` during `money()`. | Caught `InvalidOperation` in `parse_amount_with_note`, converting extreme overflows to `CellError("exceeds supported numeric precision")` (`INVALID_ROW`). | `itc_guard/normalise.py` | `test_phase6_numeric_extremes_long_fields_cross_dataset_and_db_interruption` |
| **Phase 7 Config & Non-LLM Preflight** | `preflight.py --skip-llm` printed skipped LLM check as `PASS`; lacked `--local` / `--json` & static checks. | Added `validate_static_config` & `--validate-only` in `setup_agent.py`; added `--local`, `--json`, `--db`, `--inputs-dir`, `OUTBOUND_URL_ALLOWED_HOSTS` check, and explicit `SKIP` status (never `PASS`) for skipped/offline items. | `scripts/setup_agent.py`, `scripts/preflight.py` | [`tests/test_preflight.py`](../../tests/test_preflight.py) (`4/4` PASS), [`tests/test_setup_agent.py`](../../tests/test_setup_agent.py) (`3/3` PASS) |
| **Phase 8 Repeatable `qa-local`** | No isolated single-command local QA runner existed. | Added `scripts/qa_local.py` & `.\make.ps1 qa-local` running all 13 checks in isolated temp directories (verifying `sha256(outputs/itc.db)` unchanged) and writing JSON + Markdown summaries. | `scripts/qa_local.py`, `make.ps1` | [`outputs/runs/qa-local-latest.md`](../../outputs/runs/qa-local-latest.md) (`13/13` PASS) |

---

## 2. Verified vs. Blocked vs. Workspace Status

### A. Verified Passing (`.\make.ps1 qa-local` — `13 / 13 PASS`, `110.22s`)

- **Isolated Workspace Guarantee:** `workspace_db_untouched: true` (`outputs/runs/qa-local-latest.json`).
- **Gold Cases:** `47 / 47` tests in `tests/test_cases.py` (`1.33s`) — all 19 gold cases & expected outputs preserved untouched.
- **Blind Held-Out Cases:** `30 / 30` MCP E2E tests passing (`33.59s`) with `₹0.00` discrepancy vs the updated order-invariant independent oracle (`29/30` identical to pre-remediation snapshots; `b15_hard` differs by 1 row because its conflicting 2B duplicate rows 69/79 now follow the deterministic Phase 2 rule; pre-remediation files in `tests/blind_heldout_expected/` preserved untouched).
- **Financial Oracle:** `36 / 36` (`1.41s`); **Synthetic Generator:** `11 / 11` (`1.80s`); **Adversarial Edge Cases:** `16 / 16` (`0.97s`); **Metamorphic (25 permutations + renamed-bytes + cap):** `10 / 10` (`2.50s`); **Offline MCP Integration & Annotations:** `6 / 6` (`7.24s`); **Audit Integrity & Checkpoint:** `7 / 7` (`1.78s`); **Recovery & `P1-7` Reset:** `3 / 3` (`8.28s`); **Security, Concurrency & Extremes:** `18 / 18` (`13.88s`); **Core Units & Config/Preflight:** `250 / 250` (`27.00s`).
- **Lint & Format:** `ruff check .` (`0` errors) and `ruff format --check .` (`42 files already formatted`).

### B. Observed Live Workspace State (`python scripts/preflight.py --local`)

Running non-LLM preflight directly against the active workspace observed:
- `PASS`: Static config & env (`TRUEFORGE_BASE_URL=http://localhost:8790`, `ITC_MCP_URL=http://127.0.0.1:8765/mcp`, `ITC_MODEL=google-gemini/gemini-3-1-flash-lite-preview`, `instr_sha=78f45525a911`).
- `PASS`: TrueForge `:8790` HTTP 200, MCP `:8765` live (8 tools) & registered, Agent spec matches (`model=google-gemini/gemini-3-1-flash-lite-preview`, `approvals=['send_vendor_email', 'post_journal_entry']`, `iter=30`), Viewer `:8501` HTTP 200, launcher `ipv4first` + `OUTBOUND_URL_ALLOWED_HOSTS`.
- `SKIP`: `ITC_MODEL trivial turn` (`NOT TESTED (--local mode; no LLM calls)`), `Git clean & tagged-ready` (uncommitted sprint changes).
- `FAIL` (expected pre-demo workspace state): `Demo DB clean` (`datasets=1, outbox=2, ledger=1, action_executions=3`), `inputs/ empty` (`gstr2b.csv`, `purchase_register.csv` from prior manual session), and `Audit verify OK` (`BROKEN: external audit checkpoint missing at itc.db.audit_checkpoint.json (rows=39)` on that legacy pre-Phase-3 DB).

### C. Blocked / Untested Pending Credits

- Live TrueForge multi-turn tool-calling flows (`load_month` → `reconcile` → `ask_user_question` → `approve/deny` → `export_report`).
- Live TrueForge approval-card UI enforcement & live `--interrupt-after-first-action` crash recovery.
- Live `preflight.py` `ITC_MODEL trivial turn` check.

---

## 3. Financial Assumptions & Residual Limitations

1. **Financial Accounting Assumptions ([`FINANCIAL_RULES_REVIEW.md`](FINANCIAL_RULES_REVIEW.md)):**
   - Credit/debit notes, RCM, imports/ISD, Section 17(5) blocked credits, and multi-month reconciliation are out of scope per [`AGENTS.md`](../../AGENTS.md); positive-encoded credit notes cannot be distinguished without a CSV `document_type` column.
   - `MATCHED` within `±₹1.00` credits `books_tax` (`E9`), and pure CGST↔SGST swaps with `igst=0` fall under `VALUE_MISMATCH` (`E10`); changing either requires PO sign-off as it alters committed gold baselines.
2. **Audit Checkpoint Trust Model:**
   - `.audit_checkpoint.json` detects tail truncation, table wipes, sequence gaps, and split-tx drift against a standalone host checkpoint, but an attacker with host OS write access to both the DB and sibling JSON file can forge an empty or truncated pair; production deployments should ship checkpoints/digests off-host.

---

## 4. Remaining Actions Before Live Judging (Once Credits Arrive)

1. Provision a funded/unthrottled API key for `ITC_MODEL` in TrueForge Settings (`500 RPD` free tier will fail multi-suite runs).
2. Clear legacy pre-sprint demo state before starting the demo (`del outputs\itc.db`, `del outputs\itc.db.audit_checkpoint.json`, `del inputs\*.csv`), then commit/tag if clean git tree is required.
3. Run `.\make.ps1 preflight` (without `--local` or `--skip-llm`) and verify `PASS` on every check before judge execution.
4. Run live validation (`.\make.ps1 e2e c00_rubric_example --live`, recovery interrupt tests, and live `heldout`).
