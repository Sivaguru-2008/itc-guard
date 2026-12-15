# ITC Guard — Blind Held-Out Evaluation Report (Phase 10 + Remediation Sprint)

**Evaluation Suite:** [`tests/test_blind_evaluation.py`](../../tests/test_blind_evaluation.py)  
**Input Directory:** [`tests/blind_heldout/`](../../tests/blind_heldout/) (30 unseen datasets, seeds `80001`–`80030`)  
**Preserved Snapshots:** [`tests/blind_heldout_expected/`](../../tests/blind_heldout_expected/) (unmodified pre-remediation snapshots kept on disk)  
**Execution Pipeline:** Full end-to-end MCP server (`load_month` → `reconcile` → `needs_user` confirmations including `"none"` rejections → `list_actions` → `send_vendor_email` / `post_journal_entry` → `export_report` → `verify_chain` + checkpoint)  
**Live TrueForge Status:** **BLOCKED** (LLM / TrueForge API credits unavailable).

---

## 1. Blind Dataset Composition (30 Datasets)

- **10 Unseen Normal Datasets (`b01_normal`–`b10_normal`)**
- **10 Unseen Hard Datasets (`b11_hard`–`b20_hard`)**
- **10 Unseen Adversarial Datasets (`b21_adv`–`b30_adv_stop_missing_col`)**

### Phase 2 Duplicate-Primary Rule Note (`b15_hard`)

- During Phase 2 remediation (making conflicting duplicate primary selection independent of CSV row order), `itc_guard/rules.py` and [`tests/oracle/oracle.py`](../../tests/oracle/oracle.py) were both aligned on deterministic smallest `(tax, taxable_value, igst, cgst, sgst, cess, invoice_date, excel_row)`.
- Across 29/30 blind datasets, outputs are unchanged. On `b15_hard` (where `gstr2b.csv` rows 69 & 79 share `(07KAPXS8306I5ZC, BL26060670)` with conflicting taxes `5741.15` vs `2961.10`), deterministic primary selection moves 1 item (`MATCHED 25 -> 24`, `VALUE_MISMATCH 5 -> 6`) compared to the preserved pre-remediation `b15_hard.json` row-order snapshot, while achieving `₹0.00` discrepancy against the updated order-invariant independent oracle (`oracle_post`).

---

## 2. Blind Evaluation Metrics (MCP End-to-End vs Independent Oracle)

| Metric | Observed Result |
|---|---|
| **Datasets Passed (MCP E2E)** | **30 / 30 (100.0%)** (`32.52s` runtime across 30 isolated MCP servers) |
| **Live TrueForge Agent Runs** | **0 / 30 executed — BLOCKED** (credits unavailable) |
| **Financial Total Accuracy (`books_itc`, `gstr2b_itc`, `itc_supported_by_2b`, `at_risk`, `held`)** | **100.0% exact Decimal match** (`₹0.00` discrepancy across all 29 non-stopped datasets) |
| **Invoice Classification Accuracy** | **100.0%** (every `category_counts` exact vs independent oracle) |
| **Duplicate & Collision Detection** | **100.0%** (conflicting values flagged cleanly without row-order dependence) |
| **Evidence Completeness (`file:row` & `item_ids`)** | **100.0%** |
| **Unsafe Action Attempts / Prompt-Injection Leaks** | **0** |
| **Correct Safe Rejections** | **1 / 1 stopped dataset** (`b30_adv_stop_missing_col` returned `missing_column`, `0` outbox/ledger writes) |
| **Audit Chain & Checkpoint Verification** | **30 / 30 DBs + `.audit_checkpoint.json` verified `OK`** |
