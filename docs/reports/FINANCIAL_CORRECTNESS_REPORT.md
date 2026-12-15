# ITC Guard — Independent Financial Correctness Report (Phase 2)

**Oracle Implementation:** [`tests/oracle/oracle.py`](../../tests/oracle/oracle.py)  
**Test Suite:** [`tests/oracle/test_financial_correctness.py`](../../tests/oracle/test_financial_correctness.py)  
**Result:** **36 / 36 passed** (`2.72s`) — **0 discrepancies** against documented rules; **1 parser defect** (`P1-4`, `"Taxable Value Rs."` header without parentheses) confirmed.

---

## 1. Documented Financial Rules & Domain Assumptions

Before comparing against the production engine, the independent oracle (`tests/oracle/oracle.py`) was written from first principles using **only Python stdlib** (`decimal.Decimal`, `csv`, `re`, `datetime`) and verified via AST (`test_oracle_has_zero_production_imports`) to have **zero imports** from `itc_guard` or `rapidfuzz`.

### Explicit Rules & Potential GST Ambiguities Documented

1. **Exact Decimal Rounding (`E3`, Decision 2):** All monetary cells are parsed as `Decimal` and rounded `ROUND_HALF_UP` to `0.01` INR upon ingestion. All tolerances (`±₹1.00` inclusive) and sums operate on the rounded values.
2. **Tax Definition (Decision 2 & 17):** Row tax = `igst + cgst + sgst + cess` (blank tax heads = `0.00`).
3. **Matched Tax Basis (`E9`):** A `MATCHED` row (or confirmed `PROBABLE_MATCH` / `AMBIGUOUS_MATCH`) contributes **`books_tax`** to `itc_supported_by_2b`, even if `gstr2b_tax` differs by up to `±₹1.00` (e.g., `books=180.00, 2B=179.00 -> supported=180.00`). *(Domain note: Under conservative GSTR-2B rule 36(4) practice, some accountants cap at `min(books, 2B)` even inside tolerance; ITC Guard explicitly documents `E9` as books tax.)*
4. **Tax-Head Mismatch Precedence (`E10`):** Fires when total tax is within `₹1.00` AND `abs(books_igst - 2b_igst) > ₹1.00`. Taxable value is **not** checked by Rule 4, and CGST-vs-SGST swaps (`igst=0` on both sides) fall through to `VALUE_MISMATCH`.
5. **Value Mismatch Excess in 2B (`E16`):** When `2B_tax > books_tax` (`> ₹1.00` difference), `itc_supported_by_2b = min(books_tax, 2B_tax) = books_tax` and `at_risk = 0.00`, while `action = "vendor_email"` is still proposed.
6. **Credit / Debit Notes (`Decision 15`, `E2`):** Any negative amount or `taxable_value == 0` is classified `INVALID_ROW` (out of scope). Because the CSV schema has no `document_type` column, a credit/debit note encoded with positive numbers would be treated as an invoice.
7. **Zero-Tax Exempt/Nil Invoices:** `taxable_value > 0` with all tax heads `0.00` is valid (`books_tax = 0.00`).
8. **Reporting Period / Date Gap (`Decision 5`):** Exact key matches (`GSTIN + normalised invoice_no`) ignore invoice date differences (only noted in `reason`); probable matches enforce `<= 7` days.
9. **GSTIN Format (`Decision 3`):** Regex `^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$` plus mod-36 check digit. Any two digits `00`–`99` pass the state-code regex (not restricted to `01`–`38`/`97`/`99`).

---

## 2. Floating-Point Rounding Risk Investigation

We explicitly tested binary floating-point hazards in `test_16_decimal_precision_and_float_rounding_traps` and `test_23_very_large_invoice_values`:

| Trap Input | IEEE-754 `float` Risk | Exact `Decimal` (`ROUND_HALF_UP`) | Production Output |
|------------|-----------------------|------------------------------------|-------------------|
| `"2.675"` | `round(2.675, 2) == 2.67` (binary representation `< 2.675`) | `"2.68"` | `"2.68"` (PASS) |
| `"0.005"` / `"0.004"` | Round-half-even / binary drift | `"0.01"` / `"0.00"` | `"0.01"` / `"0.00"` (PASS) |
| `"0.10" + "0.20"` | `0.30000000000000004` | `"0.30"` | `"0.30"` (PASS) |
| `"999999999999.99"` (₹1,00,000 Cr) | Exceeds 53-bit float cent precision (`2^53 ≈ 9e15` cents) | `"999999999999.99"` | `"179999999999.99"` tax exact (PASS) |

**Conclusion:** Production code (`itc_guard/normalise.py`, `rules.py`, `report.py`, `store.py`) uses `decimal.Decimal` throughout with zero `float` conversions for monetary fields.

---

## 3. Scenario Coverage Matrix (25 Scenarios + 19 Gold Cases)

| # | Scenario | Test Function | Counts / Totals Match Oracle | Evidence Refs (`file:row`) | Result |
|---|----------|---------------|-----------------------------|---------------------------|--------|
| 1 | Exact invoice matches | `test_01_exact_invoice_matches` | Exact | Exact | PASS |
| 2 | Missing from GSTR-2B | `test_02_03_missing_in_2b_and_missing_in_books` | Exact | Exact | PASS |
| 3 | Missing from purchase register | `test_02_03_missing_in_2b_and_missing_in_books` | Exact | Exact | PASS |
| 4 | Taxable value differences (`1.00` vs `1.01`) | `test_04_taxable_value_differences` | Exact | Exact | PASS |
| 5 | CGST differences | `test_05_06_07_cgst_sgst_igst_differences` | Exact | Exact | PASS |
| 6 | SGST differences | `test_05_06_07_cgst_sgst_igst_differences` | Exact | Exact | PASS |
| 7 | IGST differences & tax-head swap | `test_05_06_07_cgst_sgst_igst_differences` | Exact | Exact | PASS |
| 8 | GSTIN mismatches (same inv no) | `test_08_gstin_mismatch_same_invoice_no` | Exact | Exact | PASS |
| 9 | Duplicates in books / 2B | `test_09_10_duplicates_in_either_and_both_datasets` | Exact | Exact | PASS |
| 10 | Duplicates across both datasets | `test_09_10_duplicates_in_either_and_both_datasets` | Exact | Exact | PASS |
| 11 | Credit notes (negative -> invalid) | `test_11_12_14_15_credit_debit_zero_negative_out_of_scope` | Exact | Exact | PASS |
| 12 | Debit notes (out of scope) | Documented in §1.6 (no `doc_type` column) | N/A | N/A | DOCUMENTED |
| 13 | Date & reporting-period mismatches | `test_13_date_and_reporting_period_mismatches` | Exact | Exact | PASS |
| 14 | Zero-value invoices (`tv=0` vs `tax=0`) | `test_11_12_14_15_credit_debit_zero_negative_out_of_scope` | Exact | Exact | PASS |
| 15 | Negative values & reversals | `test_11_12_14_15_credit_debit_zero_negative_out_of_scope` | Exact | Exact | PASS |
| 16 | Decimal precision & float traps | `test_16_decimal_precision_and_float_rounding_traps` | Exact | Exact | PASS |
| 17 | Missing mandatory fields | `test_17_20_21_22_missing_fields_bad_dates_bad_gstin_bad_numbers` | Exact | Exact | PASS |
| 18 | Empty datasets | `test_18_empty_datasets` | Exact stop (`empty_file`) | N/A | PASS |
| 19 | Header variations (portal, cess, `Rs.`) | `test_19_header_variations_portal_and_cess`, `test_19b_...` | Portal+Cess PASS; `Taxable Value Rs.` **DEFECT** | Exact / Stopped | **1 DEFECT (`P1-4`)** |
| 20 | Invalid date formats | `test_17_20_21_22_...` | Exact | Exact | PASS |
| 21 | Invalid GSTIN formats / checksum | `test_17_20_21_22_...` | Exact | Exact | PASS |
| 22 | Invalid numeric values | `test_17_20_21_22_...` | Exact | Exact | PASS |
| 23 | Very large invoice values (`10^12 - 0.01`) | `test_23_very_large_invoice_values` | Exact | Exact | PASS |
| 24 | Multiple vendors with similar names | `test_24_multiple_vendors_similar_names` | Exact (no false cross-GSTIN match) | Exact | PASS |
| 25 | Multiple invoices with similar numbers | `test_25_multiple_invoices_similar_numbers` | Exact (`AMBIGUOUS_MATCH` + `PROBABLE_MATCH`) | Exact | PASS |
| Gold | All 19 committed cases (`c00`–`c17` + `answers*.json`) | `test_oracle_agrees_with_production_and_gold_expected` | **0.00 INR diff** on all 19 | Exact | **19/19 PASS** |

---

## 4. Defect Confirmed in Phase 2

- **Defect `P1-4` (Medium): Header currency suffix `Rs.` without parentheses breaks `normalise_header`**
  - **Location:** `itc_guard/validate.py:54` (`_HEADER_CURRENCY_WORD = re.compile(r"\b(?:rs\.?|inr)\b", re.IGNORECASE)`).
  - **Reproduction:** Header `"Taxable Value Rs."` (no parentheses) leaves a trailing `"."` (`"taxablevalue."`) because `\b` does not match between `.` and whitespace/EOL, causing a false `missing_column` stop.
  - **Status:** Confirmed via initial probe, then **FIXED** in `itc_guard/validate.py:54` (`_HEADER_CURRENCY_WORD = re.compile(r"\b(?:rs\.?(?!\w)|inr\b)", re.IGNORECASE)`) and locked with regression test `test_19b_header_variation_taxable_value_rs_dot` (**PASS**).
