# ITC Guard — Metamorphic Test Report (Phase 5 + Phase 2 Remediation)

**Test Suite:** [`tests/test_metamorphic.py`](../../tests/test_metamorphic.py)  
**Result:** Automated permutation, file-identity, boundary, and determinism checks verifying zero unexpected exceptions.

---

## Metamorphic Relation Results

| # | Transformation | Expected Invariant | Observed Result | Resolution / Notes |
|---|---|---|---|---|
| 1 | **Row shuffling — identical copies** (`c00`, `c06` × 3 seeds) | Category counts & all 5 totals unchanged | **PASS** | Exact `Decimal` match preserved. |
| 1b | **Row shuffling — conflicting-value duplicates** (25 random permutations across both books & GSTR-2B) | Primary copy selected deterministically independent of row order; counts & totals identical; original `file:row` preserved | **PASS (Remediated)** | `rules.py` selects primary deterministically by smallest `(tax, taxable_value, igst, cgst, sgst, cess, invoice_date, row)`, preserves `file:row`, and records `"conflicting values vs ..."` in `reason` (`test_m1_conflicting_duplicate_permutations_are_order_invariant`). |
| 2 | **File renaming (direct engine)** | Totals & counts invariant; `file:row` refs track actual filenames (`E15`) | **PASS** | Verified in `test_m2_rename_input_files_preserves_totals_updates_refs`. |
| 2b | **Identical CSV bytes under different filenames (MCP / Store)** | Distinct `dataset_id`s generated; `books_ref` / `gstr2b_ref` remain faithful per dataset | **PASS (Remediated)** | `dataset_id_for_bytes` hashes length-framed `(register_file, gstr2b_file, register_bytes, gstr2b_bytes)` (`test_m2b_identical_bytes_different_filenames_distinct_dataset_id_and_correct_refs`). Identical filenames + identical bytes remain idempotently content-addressed. |
| 3 | **Add exact matched invoice to both files** | `MATCHED` +1; `itc_supported_by_2b` +tax; `at_risk` unchanged | **PASS** | Exact `+1800.00` supported ITC. |
| 4 | **Add invoice to one file only** | Books-only -> `MISSING_IN_2B` +1 & `at_risk` +tax; 2B-only -> `MISSING_IN_BOOKS` +1 & `gstr2b_itc` +tax | **PASS** | `itc_supported_by_2b` unchanged in both directions. |
| 5 | **Duplicate an invoice in books** | `DUPLICATE_IN_BOOKS` +1; `itc_supported_by_2b` NOT inflated | **PASS** | Per Decision 9, `books_itc` and `at_risk` increase by duplicate tax. |
| 6 | **Perturb taxable value by ₹100 / CGST by ₹100** | `MATCHED -> VALUE_MISMATCH`; exact ₹100 difference reported | **PASS** | Taxable-only delta keeps `at_risk = 0.00` with `vendor_email`; 2B CGST `-100` adds `100.00` to `at_risk`. |
| 7 | **Add unrelated vendor** | Existing item categories, supported ITC, and at-risk untouched | **PASS** | Zero cross-GSTIN interference. |
| 8 | **Single-month-pair restriction / Batch split** | Single buyer GSTIN, single month, `<= 500` rows; batch splitting unsupported | **DOCUMENTED & ENFORCED** | `load_month` description documents single-month-pair restriction (no cross-batch matching); `> 500` rows stops with `too_many_rows`; cross-batch splitting is explicitly non-invariant (`test_m8_batch_splitting_not_supported_and_breaks_cross_batch_matching`). |
| 9 | **Identical repeat run** (`c12_everything_500`) | Byte-identical `report.to_json()` | **PASS** | 100% deterministic. |
