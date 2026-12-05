# ITC Guard

A TrueForge agent that reconciles one GSTIN's GSTR-2B (B2B) against its purchase register for one
month, reports input tax credit that is supported by 2B (`itc_supported_by_2b`), at risk, or needs
review — every figure traced to `file:row` — and, only after human approval, emails vendors (mock
outbox) and posts hold/reversal entries (mock ledger).

> Reconciliation assessment against GSTR-2B, not a determination of legal ITC eligibility (s.16/17
> conditions not checked).

Work in progress for the TrueFoundry Forge-a-thon finale. The full specification is in
[AGENTS.md](AGENTS.md); platform API notes are in [docs/PLATFORM_NOTES.md](docs/PLATFORM_NOTES.md).

All data in this repository is synthetic.

## For judges: rubric

The complete rubric, with a worked 6-invoice example you can redo in Excel, is in
**[docs/RUBRIC.md](docs/RUBRIC.md)**. In short:

1. **Input format.** Two CSVs for one buyer GSTIN and one month, `purchase_register.csv` and
   `gstr2b.csv`, each with either canonical columns (`gstin, supplier_name, invoice_no, invoice_date,
   taxable_value, igst, cgst, sgst`, optional `cess`) or GST portal headers (`GSTIN of supplier`,
   `Trade/Legal name`, `Invoice number`, `Invoice Date`, `Taxable Value (₹)`, `Integrated Tax(₹)`,
   `Central Tax(₹)`, `State/UT Tax(₹)`, optional `Cess(₹)`), at most 500 rows and 2 MB per file.
   Dates `YYYY-MM-DD` or `DD-MM-YYYY`; `₹`, `Rs`, `Rs.`, `INR`, `?` (cp1252 mangled `₹`) and commas
   allowed. GSTINs are upper-cased; invoice numbers keep only `A–Z 0–9`. Tolerance ₹1 per amount.
2. **Make a new case.** Edit a sample under `cases/` in Excel, or run
   `python scripts/gen_case.py --name my_case --rows 120 --seed 7 --faults dup,taxhead,typo`
   (writes both CSVs and the right answer, `expected.json`).
3. **Work out the right answer.** Apply the rules in order — invalid row, duplicate in books,
   matched, tax-head mismatch, value mismatch, probable match, ambiguous match, missing in 2B,
   missing in books — then the totals: `itc_supported_by_2b` = matched books tax + lower of books/2B
   tax on value mismatches (+ confirmed probable/ambiguous matches); `at_risk` = books ITC −
   `itc_supported_by_2b`.
4. **What counts as correct.** Every invoice in the right category with its source row; totals within
   ₹1; every invoice that is not matched listed with a reason.
5. **Hard cases.** Duplicates (including normalisation collisions), tax-head swap, probable and
   ambiguous matches (agent must ask), invalid rows (including negative amounts and zero taxable
   value), whole-file stops (empty, missing column, > 500 rows, > 2 MB, malformed CSV), and an
   instruction planted in `supplier_name`.
