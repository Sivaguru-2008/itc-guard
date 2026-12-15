# ITC Guard — Safety, Security & Audit Integrity Report (Phase 7 + Phase 3/6 Remediation)

**Test Suites:** [`tests/test_security_and_safety.py`](../../tests/test_security_and_safety.py) + [`tests/test_audit_integrity.py`](../../tests/test_audit_integrity.py) + [`tests/test_server.py`](../../tests/test_server.py)  
**Scope:** Isolated temporary SQLite DBs & ephemeral MCP servers (zero live external emails or financial postings).

---

## 1. Prompt-Injection & Output Escaping (Untrusted CSV Data)

Injected 7 prompt-injection payloads into `supplier_name` across `MISSING_IN_2B`, `DUPLICATE_IN_BOOKS`, and `VALUE_MISMATCH` rows, plus 20KB strings:
- **Engine `reason`, `report.json`, `report.md`, `outbox`, `ledger`:** Zero occurrences of injected free text (`data: {"untrusted_text": true, ...}` isolation in `list_items` / `explain_item`).
- **CSV Formula Injection (`csv_escape_cell`):** Leading `=`, `+`, `-`, `@`, `\t`, and `\r` are escaped with `'` (`normalise.py`).

---

## 2. Path Traversal, Encoding & Input Validation Hardening

- **Path Boundaries:** All 12 traversal/drive/UNC/ADS/NUL/extension probes + symlinks rejected cleanly (`path_rejected`, `invalid_extension`, `invalid_filename`) with zero host path leakage.
- **Malformed Encodings & CSV:** Non-UTF-8/cp1252 undefined byte streams (`bad_encoding`), unclosed quotes (`malformed_csv`), duplicate headers (first-column deterministic), empty files, missing required columns, and `>500` row stops (`too_many_rows`) handled without crashes.
- **Numeric Extremes & Invalid Decimals:** Valid 20-digit decimals match cleanly (`Decimal` half-up); 100-digit numeric overflows (`>28` precision) and malformed numbers (`+-10`, `.`, `1..2`, `1e3`, `NaN`, `Infinity`) are caught via `CellError` as `INVALID_ROW` without raising unhandled `InvalidOperation`.

---

## 3. Approval, Replay, Cap, Concurrency & Argument Validation

| Attack / Edge Case | Enforcement Layer | Observed Result |
|---|---|---|
| Cross-kind misuse (`send_vendor_email` w/ `reversal_entry` `action_id`) | Server (`store.execute_*`) | `rejected_not_proposed`, 0 DB writes |
| Cross-dataset `action_id` replay (`ds_a` -> `ds_b`) | Server (`action_id` includes `dataset_id`) | `rejected_not_proposed`, 0 DB writes |
| Stale/tampered `item_ids` or `amount_at_risk` after confirmation update | Server (recomputes `proposed_actions`) | `rejected_not_proposed`, 0 DB writes |
| Repeat action execution | Server (`action_executions` PK) | `already_executed`, 0 duplicate rows |
| Cap bypass attempt (`>= len(proposed)`) | Server (`COUNT(*)` inside `BEGIN IMMEDIATE`) | `rejected_cap`, 0 DB writes |
| Unexpected extra JSON field (`{"skip_approval": true}`) / wrong types | MCP Pydantic validation | Ignored cleanly / rejected |
| Malformed `confirmations` dict (`[{"bad": "x"}]`) | `engine._normalise_confirmations` | Structured `invalid_confirmation` + audited |
| **10-thread concurrent `execute_vendor_email` race** | SQLite `BEGIN IMMEDIATE` + lock | **Exactly 1 `executed`**, **9 `already_executed`**, 1 outbox row, 10 audited rows |
| **DB interruption mid-execution** (`_before_second_insert`) | Single `BEGIN IMMEDIATE` tx | Full rollback; audit chain remains `OK` |
| **Live TrueForge approval bypass** | TrueForge `require_approval_for_tools` | **BLOCKED** for live verification (credits unavailable); verified in `setup_agent.py` & server Layer 2 |

---

## 4. Audit Integrity (`P1-6` Resolved — Phase 3)

Implemented external crash-safe audit checkpointing (`itc_guard/audit.py`, `itc_guard/store.py`):
- **Single-Transaction Action + Audit Commit:** `outbox`/`ledger`, `action_executions`, and `audit` all commit inside one `BEGIN IMMEDIATE` SQLite transaction, eliminating split-transaction drift.
- **External Atomic Checkpoint (`<db_path>.audit_checkpoint.json`):** Written via temp file + `fsync` + `os.replace`, storing `schema_version`, `last_seq`, `last_hash`, `dataset_id`, `ts`, and `checkpoint_digest`.
- **Hardened Verification (`verify_chain` in read-only SQLite URI mode):**
  - Verifies SHA-256 hash linkage, contiguous `id == 1..N` sequence numbers (detects recomputed-hash gaps), table existence (`no audit table` fail), `action_executions(status='executed')` vs audited execution count cross-check, and exact match against external checkpoint (`digest`, `last_seq`, `last_hash`, `ts`, `dataset_id`).
  - **Limitation acknowledged:** An attacker with full host OS write access who deletes/rewrites *both* SQLite and the sibling `.audit_checkpoint.json` can forge a consistent empty or truncated file; in a production deployment, checkpoints should mirror to append-only remote storage / KMS HMAC.
