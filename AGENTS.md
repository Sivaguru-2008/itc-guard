# AGENTS.md — ITC Guard specification

This is the permanent spec for ITC Guard. Every phase builds to it exactly. If code and this file
disagree, this file wins until it is changed in its own commit.

## Product

ITC Guard is a TrueForge agent that reconciles one GSTIN's **GSTR-2B (B2B section)** against its
**purchase register** for one month. It reports input tax credit (ITC) that is **supported by 2B**
(`itc_supported_by_2b`), **at risk**, or **needs review**, with every figure traced to `file:row`.
Only after human approval does it email vendors (mock outbox) and post hold/reversal journal entries
(mock ledger).

**Report header line:** "Reconciliation assessment against GSTR-2B, not a determination of legal ITC
eligibility (s.16/17 conditions not checked)."

**User:** an SME accountant or CA article assistant preparing GSTR-3B.

## Golden rule

**The LLM never computes a number.** Deterministic Python computes every figure. The model
orchestrates, asks, explains and requests actions.

## Input card

- Two files, `purchase_register.csv` (books) and `gstr2b.csv` (2B), with canonical columns:
  `gstin, supplier_name, invoice_no, invoice_date, taxable_value, igst, cgst, sgst` (plus optional
  `cess`, default 0) OR GST portal columns (`GSTIN of supplier`, `Trade/Legal name`, `Invoice number`,
  `Invoice Date`, `Taxable Value (₹)`, `Integrated Tax(₹)`, `Central Tax(₹)`, `State/UT Tax(₹)`,
  optional `Cess(₹)`), matched case-, space- and `₹`/`Rs`-insensitively.
- At most **500 data rows** each, and at most **2 MB** per file.
- Dates: `YYYY-MM-DD` or `DD-MM-YYYY`.
- Amounts: INR. Commas and prefixes `Rs`, `Rs.`, `INR`, `₹`, and `?` immediately before a digit
  (cp1252 Excel mangling `₹`) are stripped before parsing.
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
| 1 | `INVALID_ROW` | GSTIN fails format or checksum, a required field is empty, an amount is not numeric or negative, or `taxable_value = 0` | No ITC; reason listed | None |
| 2 | `DUPLICATE_IN_BOOKS` | Same key repeats in the register | First copy processed normally; each extra copy is at risk | Reversal entry (gated) |
| 3 | `MATCHED` | Key in 2B; `taxable_value`, `igst`, `cgst`, `sgst`, `cess` all within ₹1 | Supported by 2B in full (books tax) | None |
| 4 | `TAX_HEAD_MISMATCH` | Key found; total tax within ₹1 but the IGST vs CGST+SGST split differs | Not supported by 2B | Vendor email (gated) |
| 5 | `VALUE_MISMATCH` | Key found; any other difference > ₹1 | Supported by 2B = min(books tax, 2B tax); remainder at risk | Vendor email (gated) |
| 6 | `PROBABLE_MATCH` | No key match, unique best candidate: same GSTIN, all amounts within ₹1, normalised invoice numbers differ by edit distance ≤ 2, dates within 7 days | Held until the user confirms | Agent must ask; never claims on its own |
| 6b | `AMBIGUOUS_MATCH` | Two or more candidates tie on the smallest edit distance, from either side | Held until the user chooses one candidate ref (or "none") | Agent must ask; never matched automatically |
| 7 | `MISSING_IN_2B` | In books, no counterpart in 2B | At risk | Vendor email (gated) |
| 8 | `MISSING_IN_BOOKS` | In 2B only | Not counted; review | None |

### Totals

- **ITC per books** — total tax (IGST + CGST + SGST + Cess) on books rows.
- **ITC per 2B** — total tax on 2B rows.
- **ITC supported by 2B** (`itc_supported_by_2b`) = `MATCHED` tax + `min(books tax, 2B tax)` on each
  `VALUE_MISMATCH` (+ confirmed `PROBABLE_MATCH` / `AMBIGUOUS_MATCH` items).
- **At risk** = ITC per books − `itc_supported_by_2b`.
- All totals are correct to within ₹1. **Every total lists the item ids it sums.**

### Whole-file stops

No writes, and a clear message saying exactly what is wrong, when:

- a file exceeds **2 MB**,
- a file is not valid UTF-8 or Windows-1252 or is malformed CSV (never a crash),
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
   invoice_no` (normalised)`, invoice_no_raw, books_tax, gstr2b_tax, itc_supported_by_2b, at_risk,
   reason, action` (`vendor_email` | `reversal_entry` | `ask_user` | null), plus `candidate_refs`
   for `PROBABLE_MATCH` / `AMBIGUOUS_MATCH`.
9. **Totals:** `books_itc` = tax of all valid books rows (duplicates included); `gstr2b_itc` = tax of
   all valid 2B rows; `itc_supported_by_2b` as above; `at_risk = books_itc − itc_supported_by_2b`;
   `held_pending_confirmation` = tax on unconfirmed `PROBABLE_MATCH` / `AMBIGUOUS_MATCH` (a subset
   of `at_risk`). Every total carries its `item_ids`.
10. **Gated tools are idempotent AND capped** (Phase 3). `send_vendor_email` key =
    `sha256(dataset_id|gstin)`: at most one email per vendor per dataset. (Reason: TrueForge resets
    `iteration_limit` on every approval pause, so the server must bound repeats itself.)
11. **Tool outputs return structured dicts, not JSON strings** (Phase 3): `mcp` 2.3 wraps a `-> str`
    return as `{"result": "<text>"}` and the payload gets double-encoded.
12. **Rename `claimable` to `itc_supported_by_2b` everywhere** (Phase 2b). Report header line:
    "Reconciliation assessment against GSTR-2B, not a determination of legal ITC eligibility
    (s.16/17 conditions not checked)."
13. **New category `AMBIGUOUS_MATCH`**, checked right after `PROBABLE_MATCH`: two or more candidates
    tie on the smallest edit distance, from either side. Held like a probable match, action
    `ask_user`, and the item lists every candidate ref (`candidate_refs`). A unique candidate stays
    `PROBABLE_MATCH`. Never matched automatically. Confirming it means choosing one candidate ref
    (or `"none"`); E20 then applies to the chosen pair.
14. **Normalisation collision in books:** two different raw invoice numbers that normalise to the
    same key in books = `DUPLICATE_IN_BOOKS`; the reason gives both NORMALISED forms plus row refs
    (keep E18: never quote raw cells).
15. **Negative amounts or `taxable_value = 0`** = `INVALID_ROW` ("credit/debit notes out of scope").
16. **Whole-file stops add:** file > 2 MB (`file_too_large`); malformed CSV (`malformed_csv`, never
    a crash). Encoding: UTF-8 (BOM ok); if not valid UTF-8, try cp1252 before stopping.
17. **Column alias map:** canonical names AND GST portal names (`GSTIN of supplier`,
    `Trade/Legal name`, `Invoice number`, `Invoice Date`, `Taxable Value (₹)`, `Integrated Tax(₹)`,
    `Central Tax(₹)`, `State/UT Tax(₹)`, `Cess(₹)`), case-, space- and `₹`/`Rs`-insensitive.
    Optional `cess` column, default 0, counted in tax.
18. **`gen_case.py` independent GSTIN check digit:** `gen_case.py` has its own GSTIN check-digit
    implementation (independent of `itc_guard.gstin`). A test cross-checks the two on 1,000 GSTINs
    plus single-character corruptions.
19. **CSV-escape helper:** any cell this project writes to output CSVs that starts with `=`, `+`,
    `-`, or `@` gets a `'` prefix.
20. **Currency prefix stripping:** amount prefixes `Rs`, `Rs.`, `INR`, `₹`, and a `?` immediately
    before a digit (cp1252 Excel mangling `₹`) are stripped; when `?` was stripped, add
    "currency symbol repaired" to the reason.
21. **Confirmed: E1–E21 as recorded** (Phase 2b). `RUBRIC.md` states E9 in one plain sentence:
    "A matched invoice counts at its purchase-register (books) tax amount."
22. **"None of these" confirmation path** (Phase 4A): a `PROBABLE_MATCH` or `AMBIGUOUS_MATCH` item
    answered `"none"` becomes `MISSING_IN_2B` (at risk; `action = "vendor_email"`, joining that
    GSTIN's `vendor_email` proposed action, which gets a new `action_id` because `item_ids`
    changed); every candidate 2B row it held (if not claimed by another confirmed item) becomes
    `MISSING_IN_BOOKS`.

### Phase 7 lead decisions (supersede earlier wording)

23. Accept two separate CSV or XLSX files with any names. Read the first worksheet with openpyxl, including native numbers and dates. Passing one file twice stops with a request for two separate files.
24. Indian day-first dates include DD/MM/YYYY and D/M/YYYY. Excel date cells are valid. Impossible or indeterminate dates are INVALID_ROW. A date outside the supplied month is processed and flagged in the reason.
25. Accept Western and Indian comma grouping. A blank or a single hyphen in a tax head means zero. Other nonnumeric amounts are invalid.
26. For otherwise eligible candidates, numeric invoice numbers differing only in leading zeros qualify as probable regardless of the number of zeros. Ties still require a choice. Never make an exact match by stripping leading zeros.
27. A valid header with zero records is a valid dataset side. Zero bytes or no header still stops, as do malformed inputs and existing size, required-column and row limits.
28. The final on-screen message lists every non-matched item, category, source refs, amount at risk and action, including denied or pending actions. Paginate long lists at 1280 px.

### Phase 25 lead decision

29. Title rows above the header are skipped. The header is the first of the first 10 non-blank records,
    tried alone and then merged with the record below it (the lower cell unless it is blank), that holds
    every required column; this reads the GST portal's two-row GSTR-2B header. Records above it are not
    items and do not count toward 500. With no complete header in that window, the file stops with
    `missing_column`, naming what the closest candidate lacks. Excel row numbers are unchanged.

### Engineer's choices, confirmed (Phase 2b, decision 21)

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
- E9. `MATCHED` (and a confirmed `PROBABLE_MATCH` / `AMBIGUOUS_MATCH`) counts at its **books** tax
  (`itc_supported_by_2b`).
- E10. Rule 4 fires when total tax is within ₹1 **and** IGST differs by more than ₹1. Taxable value
  is not looked at for rule 4.
- E11. Probable matches are assigned working down the register (books row order) when unambiguous;
  any tie on smallest edit distance from either side is `AMBIGUOUS_MATCH` (decision 13).
- E12. "Within ₹1" means a difference of at most ₹1.00; "within 7 days" means at most 7 days.
- E13. `INVALID_ROW` items carry null `books_tax` / `gstr2b_tax` and 0 `itc_supported_by_2b` / `at_risk`.
- E14. Totals' `item_ids`: `books_itc` = every non-invalid books item; `gstr2b_itc` = every item that
  has a valid 2B row; `itc_supported_by_2b` / `at_risk` = items whose amount in that column is above 0;
  `held_pending_confirmation` = unconfirmed `PROBABLE_MATCH` / `AMBIGUOUS_MATCH` items.
- E15. Row refs use the input file's actual name; ids are always `PR-<row>` / `2B-<row>`.
- E16. `VALUE_MISMATCH` asks for a vendor email even when the 2B shows more tax than the books.
- E17. An invoice number with no letters or digits after normalisation (e.g. `//-`) is `INVALID_ROW`.
  Amounts must be plain decimals: exponents (`1e3`), `NaN`, `Infinity` and `(100)` are not numbers;
  a date with a time part is not a date.
- E18. Reasons are engine text only and never quote a CSV cell (prompt-injection safety); normalised
  invoice numbers (letters and digits only) and refs may appear in them.
- E19. Reading: the header is found as in decision 29 (normally the first non-blank record) and Excel row numbers count records, so a
  quoted cell spanning lines is one row. Short rows read missing cells as blank; a repeated header
  name uses its first column.
- E20. A confirmed `PROBABLE_MATCH` or `AMBIGUOUS_MATCH` keeps its category, has
  `itc_supported_by_2b` = books tax, `at_risk` 0 and action null, and leaves
  `held_pending_confirmation`. Confirming an id that is not a `PROBABLE_MATCH` or `AMBIGUOUS_MATCH`
  item is an error.
- E21. A missing or unreadable file is an error raised to the caller, not one of the three whole-file
  stops (the server will turn it into a message in Phase 3).

## Reused work (declared in the brief)

- Patterns adapted (MIT) from
  [Aditya-j101/MCP-Finance-Reconciliation](https://github.com/Aditya-j101/MCP-Finance-Reconciliation)
  and [Ramkadammmm/FinOps-Agentic-Reconciliation](https://github.com/Ramkadammmm/FinOps-Agentic-Reconciliation).
- GST rules informed by the [India Compliance](https://github.com/resilient-tech/india-compliance)
  docs (GPL-3.0 — never copy its code).
