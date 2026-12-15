# ITC Guard — Adversarial & Edge-Case Report (Phase 4)

**Test Suite:** [`tests/test_adversarial_edge_cases.py`](../../tests/test_adversarial_edge_cases.py)  
**Result:** **16 / 16 test functions passed** (`3.92s`), zero unhandled crashes, with **3 confirmed parser/normaliser edge-case defects** documented below.

---

## 1. Input Corruption Results (Category A)

| Case | Outcome | Verdict |
|------|---------|---------|
| Missing required column | Clean `stopped` (`missing_column` naming missing fields) | PASS |
| Extra & reordered columns | Matched cleanly regardless of column order | PASS |
| Duplicate headers (`gstin,gstin`) | First column wins (`E19`) | PASS |
| Blank rows before header / mid-file / trailing | Skipped cleanly; Excel row numbers (`PR-4`) preserved | PASS |
| Empty / whitespace-only / BOM-only / header-only | Clean `stopped` (`empty_file`) | PASS |
| Unclosed quote / NUL byte / PNG binary | Clean `stopped` (`malformed_csv`), zero crashes | PASS |
| Unquoted `"` inside field (`12" Pipe Co`) | `_has_unclosed_quote` stops cleanly as `malformed_csv` (never crashes; rejects non-RFC4180 CSV) | PASS (strict RFC4180) |
| UTF-16LE file | Rejected cleanly as `malformed_csv` (NUL bytes detected) | PASS |
| Unicode (`श्री गणेश`, emoji, `\u202e` RTL), embedded commas/quotes | Reconciled cleanly (`MATCHED`); raw text isolated | PASS |
| Non-breaking space `\u00a0` vs zero-width `\u200b` in GSTIN | `\u00a0` stripped (`MATCHED`); `\u200b` rejected as `INVALID_ROW` (no false merge) | PASS |
| 50 KB `supplier_name`, 1000-char `invoice_no`, truncated short rows | Handled without crash or truncation corruption | PASS |
| **Header `"Taxable Value Rs."` (no parens)** | Initially `missing_column` (`P1-4`); **FIXED** in `validate.py:54` (`test_a02`) | **FIXED / PASS** |

---

## 2. Financial Edge-Case Results (Category B)

| Case | Outcome | Verdict |
|------|---------|---------|
| `taxable_value = 0.00` | `INVALID_ROW` (`credit/debit notes out of scope`) | PASS |
| `taxable_value > 0` with `0.00` taxes | Valid invoice (`books_tax = 0.00`) | PASS |
| Negative amounts (`-100.00`, `-0.01`) | `INVALID_ROW` | PASS |
| Signed zero (`-0.00`) in tax head | Parsed as `0.00` (not `< 0`) | Observed (Low) |
| Excessive decimals & rounding boundary (`91.004` vs `91.005`) | `91.004` -> `91.00` (`MATCHED`); `91.005` -> `91.01` (`VALUE_MISMATCH`) | PASS |
| Duplicate invoices with different amounts | 1st copy reconciled; 2nd copy `DUPLICATE_IN_BOOKS` with its own `books_tax` at risk | PASS |
| Invalid rows in report items | Preserved as `INVALID_ROW` with `file:row` ref (never silently dropped) | PASS |
| **Malformed comma grouping (`"1,2,3"`, `"1,,000"`)** | Initially accepted (`P1-5`); **FIXED** in `normalise.py:18-20,89-95` (`_COMMA_GROUPED` validation, `test_b03`) | **FIXED / PASS** |

---

## 3. Matching Edge-Case Results (Category C)

| Case | Outcome | Verdict |
|------|---------|---------|
| Leading zeroes (`INV-001` vs `INV-1`) | Edit distance 2 -> `PROBABLE_MATCH` (`ask_user`), never silently merged | PASS |
| Same invoice no under different GSTINs | `MISSING_IN_2B` + `MISSING_IN_BOOKS` | PASS |
| Same vendor name with multiple GSTINs | Treated independently by GSTIN (never falsely matched) | PASS |
| Same invoice across periods (`2026-04-01` vs `2026-11-25`) | Exact key matches with date-gap note; probable match rejected (`> 7` days) | PASS |
