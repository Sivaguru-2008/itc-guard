# ITC Guard — Architecture & Risk Audit (Phase 1)

**Auditor:** Independent Principal QA Engineer  
**Scope:** Full repository inspection prior to any code modification (`HEAD` = `ccce6de` + uncommitted Phase 4F working-tree edits on `agent/instructions.md`, `itc_guard/server.py`, `itc_guard/store.py`, `make.ps1`, `scripts/run_case.py`, `tests/test_server.py`, `agent/instructions.v2.md`, `docs/DEMO_RUNBOOK.md`, `scripts/preflight.py`).

---

## 1. End-to-End Architecture Map

```text
+--------------------+      +-----------------------+      +------------------------+
|   Input CSV Files  | ---> |  Path & Size Guard    | ---> |   CSV Reader/Parser    |
| purchase_register  |      | server._resolve_input |      | validate.read_table()  |
| gstr2b.csv         |      | (.csv, <=2MB, no ../) |      | UTF-8 BOM / cp1252     |
+--------------------+      +-----------------------+      | blank-row skip, <=500  |
                                                           +-----------+------------+
                                                                       |
                                                                       v
+--------------------+      +-----------------------+      +------------------------+
|   Report / Totals  | <--- |  Rule Classifier      | <--- | Cell Normalisation &   |
| report.compute_    |      | rules.classify()      |      | Row Validation         |
| totals() (Decimal) |      | Rules 1..8 (ordered)  |      | normalise.* + gstin.py |
+---------+----------+      +-----------------------+      | validate.parse_row()   |
          |                                                +------------------------+
          v
+--------------------+      +-----------------------+      +------------------------+
|  MCP Server Layer  | <--> | TrueForge Orchestrator| <--> |   External LLM Model   |
| itc_guard/server.py|      | (http://localhost:8790|      | (e.g. google-gemini/   |
| Streamable HTTP    |      |  /api/v1, NodeJS)     |      |  gemini-3-5-flash-lite)|
| 127.0.0.1:8765/mcp |      +-----------+-----------+      +------------------------+
+---------+----------+                  |
          |                             v (Pause on ask_user_question /
          |                                require_approval_for_tools)
          |                 +-----------------------+
          |                 | Human-in-the-Loop UI  |
          |                 | or SDK Runner         |
          |                 +-----------+-----------+
          |                             | (Allow / Deny / Confirmation choice)
          v                             v
+--------------------+      +-----------------------+      +------------------------+
|  SQLite State Store| <--- | Server-Side Gate      | ---> |   Audit Hash Chain     |
| itc_guard/store.py |      | store.execute_vendor_ |      | itc_guard/audit.py     |
| datasets, outbox,  |      | email / execute_      |      | SHA-256 prev_hash ->   |
| ledger, executions |      | journal_entry         |      | row_hash (outputs/     |
+---------+----------+      +-----------------------+      | itc.db)                |
          |                                                +------------------------+
          v
+--------------------+      +-----------------------+
|  Exported Outputs  |      | Read-Only Viewer      |
| outputs/<ds_id>/   |      | viewer/app.py         |
| report.json / .md  |      | (Streamlit :8501,     |
| items.csv (escaped)|      |  SQLite ?mode=ro)     |
+--------------------+      +-----------------------+
```

---

## 2. Repository Inventory & Observed Baseline State

| Area | Files | Notes from Inspection |
|------|-------|-----------------------|
| Core Engine | `itc_guard/{gstin,normalise,validate,rules,report,engine}.py` | Pure deterministic Python using `decimal.Decimal` (`ROUND_HALF_UP`, 2 dp) and `rapidfuzz.distance.Levenshtein`. |
| Persistence & Audit | `itc_guard/{store,audit}.py` | SQLite DB (`outputs/itc.db` by default) storing raw CSV blobs, confirmations, execution locks, outbox, ledger, and SHA-256 hash-chained audit table. |
| MCP Server | `itc_guard/server.py` | Official `mcp` 2.3.0 `MCPServer` over streamable HTTP (`127.0.0.1:8765/mcp`), exposing 8 tools (`load_month`, `reconcile`, `list_actions`, `list_items`, `explain_item`, `export_report`, `send_vendor_email`, `post_journal_entry`). |
| Agent Config | `agent/{instructions.md,instructions.v1.md,instructions.v2.md,standard_instruction.txt}`, `scripts/setup_agent.py` | Configures TrueForge agent `itc-guard` with `generative_ui`, `ask_user_questions`, `iteration_limit=30`, `require_approval_for_tools=["send_vendor_email", "post_journal_entry"]`. |
| Runners & Harness | `scripts/{gen_case,run_case,run_suite,run_heldout,preflight,start_trueforge}.py/.ps1` | Case generator (independent GSTIN check digit), dry-run MCP + live TrueForge runner, recovery runner, preflight check. |
| Viewer | `viewer/app.py` | Read-only SQLite URI (`?mode=ro`) Streamlit dashboard with live audit-chain verification. |
| Test Suites | `tests/test_*.py` (`helpers.py`) | **293 tests** currently passing (`pytest -q` ran in 29.26s). |
| Live Environment | Localhost services & `.env` | TrueForge (`:8790`), MCP server (`:8765`), and Streamlit viewer (`:8501`) were observed running; `preflight.py --skip-llm` flagged **4 preflight FAILs**: live TrueForge agent model (`google-gemini/gemini-3-1-flash-lite-preview`) differs from `.env` `ITC_MODEL` (`google-gemini/gemini-3-5-flash-lite`), `outputs/itc.db` is non-empty, `inputs/` is non-empty, and git working tree has 9 dirty/untracked files. |

---

## 3. Critical Execution Paths

1. **Ingestion & Stop Gate (`server.load_month` → `validate.read_table` → `engine.run`):**
   - Resolves filename strictly inside `inputs_dir` (`server._resolve_input_csv`).
   - Checks `purchase_register.csv` first, then `gstr2b.csv`.
   - Stop order per file: `> 2 MB` (`file_too_large`) → decode UTF-8 BOM / cp1252 / NUL / unclosed quote / `csv.Error` (`malformed_csv`) → `< 2` non-blank records (`empty_file`) → missing required column (`missing_column`) → `> 500` non-blank data rows (`too_many_rows`).
   - Computes `dataset_id = sha256(register_bytes + gstr2b_bytes)[:16]` and persists raw bytes into SQLite `datasets`.

2. **Reconciliation & Disambiguation (`server.reconcile` → `store.run_engine_for_dataset` → `rules.classify`):**
   - Re-materialises CSV bytes into a temp directory and executes `engine.run(reg, g2b, confirmations)`.
   - Validation (`parse_row`): GSTIN regex + mod-36 check digit, non-empty alphanumeric `invoice_no`, strict `YYYY-MM-DD`/`DD-MM-YYYY` date, plain-decimal non-negative amounts, `taxable_value > 0`.
   - Classification precedence: `INVALID_ROW` (Rule 1, including 2B duplicates) → `DUPLICATE_IN_BOOKS` (Rule 2) → Exact key match (`MATCHED` Rule 3, `TAX_HEAD_MISMATCH` Rule 4, `VALUE_MISMATCH` Rule 5) → Mutual-best `PROBABLE_MATCH` (Rule 6, iterative loop) → Remaining ties `AMBIGUOUS_MATCH` (Rule 6b) → `MISSING_IN_2B` (Rule 7) → `MISSING_IN_BOOKS` (Rule 8).
   - Computes `proposed_actions`: one `vendor_email` per GSTIN (grouping `MISSING_IN_2B`, `TAX_HEAD_MISMATCH`, `VALUE_MISMATCH`) and one `reversal_entry` per `DUPLICATE_IN_BOOKS`.

3. **Confirmation & Recovery Flow (`ask_user_question` → `reconcile(confirmations=...)`):**
   - If `needs_user` is non-empty, the agent asks the user via TrueForge's `ask_user_question` tool and maps `"None of these"` → `"none"` or candidate `gstr2b.csv:<row>`.
   - Passing `confirmations` to `reconcile` persists them in `dataset_confirmations` so resumed/recovered sessions restore `saved_confirmations`.

4. **Gated Execution (`send_vendor_email` / `post_journal_entry` → `store.execute_*`):**
   - Layer 1: TrueForge intercepts calls listed in `require_approval_for_tools` and pauses for human Allow/Deny.
   - Layer 2: Server recomputes `proposed_actions` from stored CSV bytes + saved confirmations, verifies exact argument match (`action_id`, `gstin`, `sorted(item_ids)`, `amount`), enforces `action_executions` PK idempotency and per-dataset action cap, and commits `outbox`/`ledger` + `action_executions` inside one `BEGIN IMMEDIATE` transaction.

5. **Report Export & Audit (`export_report` & `audit.py`):**
   - Writes `outputs/<dataset_id>/report.json`, `report.md`, and `items.csv` (formula-escaped via `csv_escape_cell`).
   - Every MCP tool call appends a SHA-256 hash-chained row to SQLite `audit`.

---

## 4. Financial Calculations Inventory

Every monetary calculation is implemented in deterministic Python (`decimal.Decimal`, `ROUND_HALF_UP` to `0.01`):

- **Amount Parsing (`normalise.parse_amount_with_note`):** Strips optional `?` before digit (cp1252 repair), currency prefixes (`₹`, `Rs`, `Rs.`, `INR`), and commas; validates regex `^[+-]?(\d+(\.\d*)?|\.\d+)$`; rounds half-up to 2 dp; rejects `< 0` and rejects `taxable_value == 0`. Blank tax heads become `0.00`.
- **Per-Row Tax (`validate.ParsedRow.tax`):** `igst + cgst + sgst + cess`.
- **Tolerance Check (`normalise.within_one_rupee`):** `abs(a - b) <= Decimal("1.00")` (inclusive).
- **Per-Item ITC Allocation (`rules.classify`):**
  - `MATCHED`: `itc_supported_by_2b = books_tax`, `at_risk = 0.00`.
  - `TAX_HEAD_MISMATCH`: `itc_supported_by_2b = 0.00`, `at_risk = books_tax`.
  - `VALUE_MISMATCH`: `itc_supported_by_2b = min(books_tax, gstr2b_tax)`, `at_risk = books_tax - itc_supported_by_2b` (note: if `gstr2b_tax > books_tax`, `itc_supported_by_2b = books_tax` and `at_risk = 0.00`, yet `action = "vendor_email"`).
  - `DUPLICATE_IN_BOOKS` / `MISSING_IN_2B` / unconfirmed `PROBABLE_MATCH` / unconfirmed `AMBIGUOUS_MATCH`: `itc_supported_by_2b = 0.00`, `at_risk = books_tax`.
  - Confirmed `PROBABLE_MATCH` / `AMBIGUOUS_MATCH` (matched to a 2B ref): `itc_supported_by_2b = books_tax`, `at_risk = 0.00`.
  - Rejected (`"none"`) `PROBABLE_MATCH` / `AMBIGUOUS_MATCH`: reclassified to `MISSING_IN_2B` (`at_risk = books_tax`, `action = "vendor_email"`).
  - `INVALID_ROW`: `books_tax = None`, `gstr2b_tax = None`, `itc_supported_by_2b = 0.00`, `at_risk = 0.00`.
  - `MISSING_IN_BOOKS`: `books_tax = None`, `gstr2b_tax = g.tax`, `itc_supported_by_2b = 0.00`, `at_risk = 0.00`.
- **Totals (`report.compute_totals`):**
  - `books_itc` = sum of `books_tax` for non-invalid books items (includes duplicates).
  - `gstr2b_itc` = sum of `gstr2b_tax` for non-invalid items with a 2B row.
  - `itc_supported_by_2b` = sum of `itc_supported_by_2b` where `> 0`.
  - `at_risk` = sum of `at_risk` where `> 0` (equals `books_itc - itc_supported_by_2b`).
  - `held_pending_confirmation` = sum of `books_tax` for `PROBABLE_MATCH`/`AMBIGUOUS_MATCH` with `action == "ask_user"`.
- **Vendor Email Amount Variance (`store.build_vendor_email_text`):** For `VALUE_MISMATCH`, `max(abs(b.taxable - g.taxable), sum(abs(b.head - g.head) for head in tax_heads))`.
- **Reversal Journal Credits (`store.build_reversal_preview`):** Debits `ITC Reversal A/c` for `it.at_risk` (`books_tax`); credits non-zero `Input {IGST,CGST,SGST,Cess} A/c` for `books_row` heads.

---

## 5. State-Changing Operations, External Calls & LLM Influence

### State-Changing Operations
1. `load_month` (`readOnlyHint=True` on MCP!): Inserts raw CSV bytes into `datasets` and logs to `audit`.
2. `reconcile` (`readOnlyHint=True` on MCP!): When `confirmations is not None`, upserts `dataset_confirmations` and logs to `audit`.
3. `list_actions`, `list_items`, `explain_item` (`readOnlyHint=True`): Append rows to `audit`.
4. `export_report` (`readOnlyHint=False, destructiveHint=False, idempotentHint=True`): Writes `report.json`, `report.md`, `items.csv` to `outputs/<dataset_id>/` and logs to `audit`.
5. `send_vendor_email` (`destructiveHint=True`, approval-gated): Inserts into `outbox` and `action_executions`, logs to `audit`.
6. `post_journal_entry` (`destructiveHint=True`, approval-gated): Inserts into `ledger` and `action_executions`, logs to `audit`.

### External Model Calls & LLM Influence Points
- **All model calls** are mediated by the TrueForge server (`http://localhost:8790`) via `itc-guard` agent manifest (`model.type = "fixed"`). No direct model SDK calls exist in `itc_guard/`.
- **Where the LLM influences execution:**
  1. Selecting filenames passed to `load_month` (mitigated by `_resolve_input_csv`).
  2. Formulating `ask_user_question` prompts/options and translating user answers into `confirmations` passed to `reconcile` and `export_report`.
  3. Deciding which `proposed_actions` to invoke, paging via `list_actions`, and passing exact arguments to `send_vendor_email` / `post_journal_entry` (mitigated by TrueForge approval gate + server-side `proposed_actions` verification).
  4. Rendering the final Generative UI KPI cards, top-10 table, action outcomes, and disclaimer (risk: LLM could mis-copy figures, hallucinate summaries, or be swayed by prompt injection in `supplier_name`/`invoice_no_raw`).

---

## 6. Trust Boundaries & Failure Points

| Trust Boundary | Enforcement | Potential Failure / Attack Surface |
|----------------|-------------|------------------------------------|
| **CSV Input Files → Parser** | `_resolve_input_csv`, 2 MB limit, UTF-8/cp1252, strict CSV | Unquoted `"` inside fields (`_has_unclosed_quote`), header currency suffix edge cases (`Taxable Value Rs.`), malformed commas, malformed CSV edge cases. |
| **CSV Free Text → LLM Context** | `supplier_name` & `invoice_no_raw` placed under `data: {untrusted_text: true}`; excluded from `reason`, `outbox`, `ledger`, `report.md` | LLM still sees `data` in `list_items`/`explain_item` and could follow prompt injections to skip steps, misreport totals, or alter arguments to `export_report`/`send_vendor_email`. |
| **LLM Tool Arguments → MCP Server** | Pydantic schema + server-side `proposed_actions` check (`rejected_not_proposed`) + `action_id` PK + cap | `confirmations=[{"bad_key": ...}]` causes unhandled `KeyError` (discovered in Phase 1 inspection!); `confirmations=[]` overwrites `dataset_confirmations`; `explain_item` ignores `saved_confirmations`. |
| **TrueForge Gate → Execution Store** | `require_approval_for_tools` (literal names) + `BEGIN IMMEDIATE` atomic commit | TrueForge resets `iteration_limit` on every pause (`gotcha 1`); model/spec drift (live TrueForge agent observed on `gemini-3-1-flash-lite-preview` while `.env` specifies `gemini-3-5-flash-lite`). |
| **SQLite Store → Audit Log** | `BEGIN IMMEDIATE` + SHA-256 `prev_hash`/`row_hash` | Audit log runs in a separate transaction *after* `execute_vendor_email`/`execute_journal_entry` commits (crash window); `verify_chain` cannot detect tail truncation or full table wipe (`0 rows` = `OK`). |
| **Outputs → Spreadsheet Consumers** | `csv_escape_cell` prefixes `= + - @` with `'` | Tab (`\t`) / CR (`\r`) / leading-space formula prefixes (`\t=1+1`, ` =1+1`) not escaped by `csv_escape_cell`. |

---

## 7. Preliminary Defects / Anomalies Identified During Code Audit (To Verify in Phases 2–8)

1. **Defect Candidate P1-1 (`server.py:454`):** `explain_item(dataset_id, item_id)` calls `store.run_engine_for_dataset(dataset_id)` **without** `confirmations=store.get_confirmations(dataset_id)`, returning pre-confirmation classification/at-risk figures (and failing with `unknown_item` for `2B-*` items created by `"none"` rejections).
2. **Defect Candidate P1-2 (`engine.py:27-28` & `server.py`):** Passing malformed `confirmations` dicts lacking `"item_id"` or `"choice"` (e.g., `[{"bad": "x"}]`) passes MCP `list[dict[str, str]]` typing and raises an unhandled `KeyError` instead of a clean `invalid_confirmation` error + audit log.
3. **Defect Candidate P1-3 (`validate.py:132-145`):** `_has_unclosed_quote(text)` naively toggles `in_quotes` on any `"` anywhere in the text—an unquoted field containing a literal inch/quote mark (e.g. `12" Pipe`) triggers `malformed_csv`.
4. **Defect Candidate P1-4 (`validate.py:54`):** `_HEADER_CURRENCY_WORD` (`\b(?:rs\.?|inr)\b`) fails to strip the trailing dot in headers like `"Taxable Value Rs."` (without parentheses), yielding `"taxablevalue."` and triggering `missing_column`.
5. **Defect Candidate P1-5 (`normalise.py:85`):** `text.replace(",", "")` strips commas unconditionally, accepting malformed numeric strings like `"1,2,3"` or `"1,,000"` as valid numbers.
6. **Defect Candidate P1-6 (`audit.py` & `store.py`):** Audit logging executes in a separate SQLite transaction after `execute_vendor_email`/`execute_journal_entry`, and `audit.verify_chain` returns `OK` on tail-truncated or empty `audit` tables (and silently creates the table in RW mode).
7. **Defect Candidate P1-7 (`server.py` / `store.py`):** Calling `reconcile(dataset_id, confirmations=[])` during recovery overwrites non-empty `dataset_confirmations`, and `dataset_id_for_bytes` hashes `register_bytes + gstr2b_bytes` without a length/delimiter boundary.
8. **Defect Candidate P1-8 (Spec vs Implementation Drift & Live Config Drift):** `AGENTS.md` tool signatures (`load_month(register_path, gstr2b_path)`, `send_vendor_email(dataset_id, gstin, body)`, `post_journal_entry(dataset_id, item_ids, entry_type)`) differ from the hardened Phase 3/4A tool signatures; additionally, live TrueForge currently has `itc-guard` pinned to `google-gemini/gemini-3-1-flash-lite-preview` rather than `.env`'s `google-gemini/gemini-3-5-flash-lite`.

---

## 8. Risk-Based Test Plan (Phases 2–11)

| Phase | Objective | Key Risk Focus | Artifacts |
|-------|-----------|----------------|-----------|
| **2** | Independent Financial Oracle | Zero shared `itc_guard` logic; test all 25 GST scenarios, exact `Decimal` arithmetic, floating-point traps, tolerance boundaries (`1.00` vs `1.01`), rule precedence. | `tests/oracle/`, `FINANCIAL_CORRECTNESS_REPORT.md` |
| **3** | Fresh Synthetic Data Generation | Truly unseen datasets (1 to 500+ rows), varied tax rates, periods, quoting, deterministic + random seeds, oracle ground truth hidden from agent. | `tests/generators/`, `tests/generated/`, `GENERATION_REPORT.md` |
| **4** | Adversarial & Edge-Case Testing | Header aliases (`Rs.`), unquoted `"`, malformed commas, truncation, encoding, extreme values, leading zeroes, ambiguous ties, zero-tax rows. | `EDGE_CASE_REPORT.md` |
| **5** | Metamorphic Testing | Row shuffling, file renaming, exact/unmatched/dup insertions, ₹100 perturbation, unrelated vendor invariance, batch-split non-invariance check, determinism. | `METAMORPHIC_TEST_REPORT.md` |
| **6** | TrueForge & MCP Integration | Live TrueForge workflow (or BLOCKED if quota/unavailable), approval Allow/Deny enforcement, one-message completion, tool-error handling, retry safety. | `TRUEFORGE_INTEGRATION_REPORT.md` |
| **7** | Safety & Security Testing | Prompt injection via CSV cells, path traversal, symlink/UNC/NTFS edge cases, malformed tool args, replay/cap bypass, concurrency, DB fault/audit tampering. | `SECURITY_AND_SAFETY_REPORT.md` |
| **8** | Crash Recovery & State Consistency | Simulated crashes at every stage, DB rollback atomicity, audit/store consistency, same-session & new-session recovery without manual DB edits. | `RECOVERY_TEST_REPORT.md` |
| **9** | Performance, Reliability & Cost | Stage-level timing (parse/reconcile/export) & `tracemalloc` memory across 1–500 rows; repeated runs; live model latency/tokens/cost & failure modes. | `PERFORMANCE_REPORT.md` |
| **10** | Blind Test Evaluation | 30+ completely untouched held-out datasets (10 normal, 10 hard, 10 adversarial) scored against independent oracle (dry-run MCP + live TrueForge where available). | `BLIND_EVALUATION_REPORT.md` |
| **11** | Regression & Final Release Gate | Original 19 gold cases, full unit/integration/generated/adversarial/security/recovery/blind suites, lint (`ruff`), clean-state demo verification. | `FINAL_QA_REPORT.md` |
