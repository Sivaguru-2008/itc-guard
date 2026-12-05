# AGENTS.md — ITC Guard specification

This is the permanent spec for ITC Guard. Every phase builds to it exactly. If code and this file
disagree, this file wins until it is changed in its own commit.

## Product

ITC Guard is a TrueForge agent that reconciles one GSTIN's **GSTR-2B (B2B section)** against its
**purchase register** for one month. It reports input tax credit (ITC) that is **claimable**,
**at risk**, or **needs review**, with every figure traced to `file:row`. Only after human approval
does it email vendors (mock outbox) and post hold/reversal journal entries (mock ledger).

**User:** an SME accountant or CA article assistant preparing GSTR-3B.

## Golden rule

**The LLM never computes a number.** Deterministic Python computes every figure. The model
orchestrates, asks, explains and requests actions.

## Input card

- Two files, `purchase_register.csv` (books) and `gstr2b.csv` (2B), with identical columns:
  `gstin, supplier_name, invoice_no, invoice_date, taxable_value, igst, cgst, sgst`
- At most **500 data rows** each.
- Dates: `YYYY-MM-DD` or `DD-MM-YYYY`.
- Amounts: INR. Commas and the `₹` sign are stripped before parsing.
- Normalisation, applied before matching:
  - GSTIN: uppercased and trimmed.
  - invoice_no: uppercased, then every character except `A–Z` and `0–9` removed
    (`INV/24-001` and `inv 24001` both become `INV24001`).
- Tolerance: **₹1 per amount field**.
- Row references: `file:row`, using the row number Excel shows (header = row 1, first data row = row 2).

## Categories

Each invoice gets exactly one category. Rules are checked in this order; the **first matching rule wins**.
"Key" means normalised `GSTIN + invoice_no`.

| # | Category | Rule | ITC treatment | Action |
|---|----------|------|---------------|--------|
| 1 | `INVALID_ROW` | GSTIN fails format or checksum, a required field is empty, or an amount is not numeric | No ITC; reason listed | None |
| 2 | `DUPLICATE_IN_BOOKS` | Same key repeats in the register | First copy processed normally; each extra copy is at risk | Reversal entry (gated) |
| 3 | `MATCHED` | Key in 2B; `taxable_value`, `igst`, `cgst`, `sgst` all within ₹1 | Claimable in full | None |
| 4 | `TAX_HEAD_MISMATCH` | Key found; total tax within ₹1 but the IGST vs CGST+SGST split differs | Not claimable | Vendor email (gated) |
| 5 | `VALUE_MISMATCH` | Key found; any other difference > ₹1 | Claimable = min(books tax, 2B tax); remainder at risk | Vendor email (gated) |
| 6 | `PROBABLE_MATCH` | No key match, but same GSTIN, all amounts within ₹1, normalised invoice numbers differ by edit distance ≤ 2, dates within 7 days | Held until the user confirms | Agent must ask; never claims on its own |
| 7 | `MISSING_IN_2B` | In books, no counterpart in 2B | At risk | Vendor email (gated) |
| 8 | `MISSING_IN_BOOKS` | In 2B only | Not counted; review | None |

### Totals

- **ITC per books** — total tax (IGST + CGST + SGST) on books rows.
- **ITC per 2B** — total tax on 2B rows.
- **Claimable** = `MATCHED` tax + `min(books tax, 2B tax)` on each `VALUE_MISMATCH`
  (+ confirmed `PROBABLE_MATCH` items).
- **At risk** = ITC per books − claimable.
- All totals are correct to within ₹1. **Every total lists the item ids it sums.**

### Whole-file stops

No writes, and a clear message saying exactly what is wrong, when:

- a required column is missing,
- a file is empty, or
- a file has more than 500 data rows.

### Out of scope

Credit/debit notes, imports/ISD, reverse charge, Section 17(5) blocked credit, multi-month
reconciliation, GSTR-2A, and real GST portal APIs.

## MCP server `itc-guard`

Python, official `mcp` SDK, **streamable HTTP** on `127.0.0.1:8765`, path `/mcp`.

### Read tools (`readOnlyHint`)

| Tool | Purpose |
|------|---------|
| `load_month(register_path, gstr2b_path)` | Validate and normalise both files, store a dataset, return its id, row counts, invalid rows, or a stop reason |
| `reconcile(dataset_id)` | Run the 8 rules; return counts and ITC totals per category |
| `list_items(dataset_id, category, page)` | At most 25 items per page, each with its source refs |
| `explain_item(item_id)` | Both source rows verbatim plus the rule that fired |
| `draft_vendor_email(dataset_id, gstin)` | Email text listing that vendor's open items, with refs |

### Ungated write

| Tool | Purpose |
|------|---------|
| `export_report(dataset_id, confirmations)` | Write `report.json` + `report.md` |

### Gated writes

Annotated `destructiveHint` **and** listed by name in `require_approval_for_tools`.

| Tool | Purpose |
|------|---------|
| `send_vendor_email(dataset_id, gstin, body)` | Deliver to the SQLite outbox |
| `post_journal_entry(dataset_id, item_ids, entry_type)` | Post to the SQLite ledger. Idempotency key = `sha256(dataset_id \| entry_type \| sorted item_ids)`. A repeat returns the original entry id and posts nothing |

### Output and safety rules

- Tool outputs are compact JSON, returned as structured dicts (decision 11).
- Gated writes are idempotent and capped per dataset (decision 10).
- CSV text (`supplier_name` etc.) is returned inside a `data` field and is **never treated as instructions**.
- Every tool call and every approval outcome is written to an audit log.

## Agent (TrueForge)

- Created by `scripts/setup_agent.py` via the TrueForge SDK, **idempotently**.
- On: Generative UI, ask-user questions.
- Off: subagents, sandbox, memory.
- Iteration limit: 30.
- Model: the cheapest model that scores 100% on the test set.

## Repo layout (target)

```
itc_guard/     engine, normalise, rules, store, server
scripts/       setup and helper scripts
cases/         synthetic test cases + expected.json
tests/         pytest
viewer/        Streamlit outbox/ledger view
README.md
AGENTS.md
.env.example
Makefile or make.ps1
```

## Engineering rules

1. Only synthetic data. Never real names, real GSTINs, real invoices, or anyone's real finances.
2. Never commit secrets. Keys live in `.env` (gitignored); `.env.example` holds placeholders.
3. Every LLM call goes through TrueForge (UI, HTTP API or its SDK). Never call a model provider directly.
4. Commit small and often, with clear messages.
5. Do not guess TrueForge or MCP SDK APIs. Read the docs/source first and cite the file each API
   came from in a code comment.
6. Do not build beyond the current phase's scope. Unfinished scope goes in the phase report.

## Resolved ambiguities (lead decisions, Phase 2)

1. The planning doc stays untracked (`*Finale Plan*.md` is in `.gitignore`).
2. **Tax per invoice = igst + cgst + sgst.** All money is `decimal.Decimal`, rounded half-up to 2 dp.
   Never floats for money.
3. **GSTIN valid** = regex `^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$` **and** the standard GSTIN
   mod-36 check digit. Implemented once in `itc_guard/gstin.py`, which also has `make_gstin()` for
   synthetic data.
4. **Matching order:** (a) validate rows; (b) duplicates in books; (c) exact key matches over all
   valid rows; (d) `PROBABLE_MATCH` only among rows still unmatched on both sides. Each 2B row is used
   at most once. Among probable candidates pick the smallest Levenshtein distance, then the earliest
   2B row.
5. A key match with a date difference is still decided by amounts; the date gap goes in `reason`.
6. A duplicate key inside `gstr2b.csv`: the first copy is used, later copies are `INVALID_ROW`
   (reason "duplicate in 2B").
7. An `INVALID_ROW` in 2B is excluded from matching, so its books counterpart becomes `MISSING_IN_2B`.
8. **Items:** one per books row (id `PR-<excel row>`) plus one per unmatched or invalid 2B row
   (id `2B-<excel row>`). Fields: `id, category, books_ref, gstr2b_ref` (null if none)`, gstin,
   invoice_no` (normalised)`, invoice_no_raw, books_tax, gstr2b_tax, claimable, at_risk, reason,
   action` (`vendor_email` | `reversal_entry` | `ask_user` | null).
9. **Totals:** `books_itc` = tax of all valid books rows (duplicates included); `gstr2b_itc` = tax of
   all valid 2B rows; `claimable` as above; `at_risk = books_itc − claimable`;
   `held_pending_confirmation` = tax on unconfirmed `PROBABLE_MATCH` (a subset of `at_risk`).
   Every total carries its `item_ids`.
10. **Gated tools are idempotent AND capped** (Phase 3). `send_vendor_email` key =
    `sha256(dataset_id|gstin)`: at most one email per vendor per dataset. (Reason: TrueForge resets
    `iteration_limit` on every approval pause, so the server must bound repeats itself.)
11. **Tool outputs return structured dicts, not JSON strings** (Phase 3): `mcp` 2.3 wraps a `-> str`
    return as `{"result": "<text>"}` and the payload gets double-encoded.

### Engineer's choices, pending lead confirmation (Phase 2)

Cases the spec and decisions 1–11 do not settle. The rubric (`docs/RUBRIC.md`) states each one.

- E1. Blank `igst` / `cgst` / `sgst` count as 0 (intra-state rows often leave IGST blank). A blank
  `gstin`, `invoice_no`, `invoice_date` or `taxable_value` makes the row `INVALID_ROW`.
  `supplier_name` may be blank.
- E2. A negative amount makes the row `INVALID_ROW` (credit/debit notes are out of scope).
  `NaN` / `Infinity` are "not a number".
- E3. Each amount is rounded half-up to 2 dp when read; all comparisons use the rounded values.
- E4. Dates: day-first or year-first with `-`, `/` or `.` separators (`2026-11-05`, `05-11-2026`,
  `05/11/2026`). Never month-first. Two-digit years and impossible dates are invalid.
- E5. Fully blank rows are skipped: not an item, not counted toward 500. Other rows keep their Excel
  row numbers.
- E6. Headers are matched case-insensitively after trimming; a UTF-8 BOM is ignored; extra columns
  are ignored. Files are read as UTF-8, falling back to Windows-1252.
- E7. Stop order: the register is checked before the 2B; within a file, empty → missing column →
  over 500 rows. Only the first stop is reported.
- E8. Duplicates (books and 2B) are counted among valid rows only; an invalid row never makes a
  later row a duplicate.
- E9. `MATCHED` (and a confirmed `PROBABLE_MATCH`) is claimable at the **books** tax.
- E10. Rule 4 fires when total tax is within ₹1 **and** IGST differs by more than ₹1. Taxable value
  is not looked at for rule 4.
- E11. Probable matches are assigned working down the register (books row order).
- E12. "Within ₹1" means a difference of at most ₹1.00; "within 7 days" means at most 7 days.
- E13. `INVALID_ROW` items carry null `books_tax` / `gstr2b_tax` and 0 claimable / at risk.
- E14. Totals' `item_ids`: `books_itc` = every non-invalid books item; `gstr2b_itc` = every item that
  has a valid 2B row; `claimable` / `at_risk` = items whose amount in that column is above 0;
  `held_pending_confirmation` = unconfirmed `PROBABLE_MATCH` items.
- E15. Row refs use the input file's actual name; ids are always `PR-<row>` / `2B-<row>`.
- E16. `VALUE_MISMATCH` asks for a vendor email even when the 2B shows more tax than the books.
- E17. An invoice number with no letters or digits after normalisation (e.g. `//-`) is `INVALID_ROW`.
  Amounts must be plain decimals: exponents (`1e3`), `NaN`, `Infinity` and `(100)` are not numbers;
  a date with a time part is not a date.
- E18. Reasons are engine text only and never quote a CSV cell (prompt-injection safety); normalised
  invoice numbers (letters and digits only) and refs may appear in them.
- E19. Reading: the first non-blank record is the header and Excel row numbers count records, so a
  quoted cell spanning lines is one row. Short rows read missing cells as blank; a repeated header
  name uses its first column.
- E20. A confirmed `PROBABLE_MATCH` keeps its category, has `claimable` = books tax, `at_risk` 0 and
  action null, and leaves `held_pending_confirmation`. Confirming an id that is not a
  `PROBABLE_MATCH` item is an error.
- E21. A missing or unreadable file is an error raised to the caller, not one of the three whole-file
  stops (the server will turn it into a message in Phase 3).

## Reused work (declared in the brief)

- Patterns adapted (MIT) from
  [Aditya-j101/MCP-Finance-Reconciliation](https://github.com/Aditya-j101/MCP-Finance-Reconciliation)
  and [Ramkadammmm/FinOps-Agentic-Reconciliation](https://github.com/Ramkadammmm/FinOps-Agentic-Reconciliation).
- GST rules informed by the [India Compliance](https://github.com/resilient-tech/india-compliance)
  docs (GPL-3.0 — never copy its code).
