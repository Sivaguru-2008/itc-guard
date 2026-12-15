# ITC Guard — Fresh Synthetic Data Generation Report (Phase 3)

**Generator:** [`tests/generators/synthetic_gen.py`](../../tests/generators/synthetic_gen.py) (zero `itc_guard` imports; zero shared logic with `scripts/gen_case.py`)  
**Expected Truth Store:** [`tests/generated_expected/`](../../tests/generated_expected/) (computed independently by [`tests/oracle/oracle.py`](../../tests/oracle/oracle.py); stored strictly separate from input directories [`tests/generated/`](../../tests/generated/))  
**Test Suite:** [`tests/generators/test_generated_suite.py`](../../tests/generators/test_generated_suite.py)  
**Result:** **11 / 11 passed** (`1.28s`), including **10 deterministic datasets** (1 to 500 rows, up to 1.85 MB) + **5 fresh `SystemRandom()` random-seed datasets** generated at runtime.

---

## 1. Diversity Parameters Covered

- **GSTINs & State Codes:** Synthetic PANs (`4th char = X`) across 8 state codes (`07`, `09`, `19`, `24`, `27`, `29`, `33`, `36`) with independently computed mod-36 check digits.
- **Tax Slabs & Cess:** `0%`, `5%`, `12%`, `18%`, `28%` plus optional `1%` Cess; intra-state (`CGST+SGST`) and inter-state (`IGST`).
- **Financial Periods:** 5 distinct months (`2025-04`, `2026-02`, `2026-08`, `2026-11`, `2027-01`).
- **Formatting & CSV Quoting:** `minimal`, `QUOTE_ALL`, `CRLF` (`\r\n`), and GST portal headers; mixed date styles (`YYYY-MM-DD`, `DD-MM-YYYY`, `DD/MM/YYYY`, `DD.MM.YYYY`); mixed currency styles (`₹`, `Rs.`, `INR`, western commas, blank zero heads).
- **Row Shuffling:** Books and GSTR-2B rows independently shuffled on multi-row fault profiles.

---

## 2. Generated Dataset Inventory (Deterministic Seeds)

| Dataset | Seed | Reg Rows | 2B Rows | Reg Size (B) | 2B Size (B) | Profile / Quoting | Oracle vs Production |
|---------|-----:|---------:|--------:|-------------:|------------:|-------------------|----------------------|
| `g01_1row_clean` | 3001 | 1 | 1 | 195 | 188 | 100% match / minimal | PASS |
| `g02_5rows_all_mismatch` | 3002 | 5 | 3 | 626 | 454 | 100% mismatch / `QUOTE_ALL` | PASS |
| `g03_25rows_mostly_match` | 3003 | 25 | 22 | 2,648 | 2,311 | Mostly match / `CRLF` | PASS |
| `g04_100rows_mostly_missing` | 3004 | 100 | 33 | 10,159 | 3,356 | Mostly missing / portal headers | PASS |
| `g05_150rows_high_dup` | 3005 | 150 | 83 | 15,962 | 8,428 | High duplicate density (67 dups) / minimal | PASS |
| `g06_250rows_mixed` | 3006 | 250 | 204 | 25,483 | 20,878 | Mixed multi-fault / portal headers | PASS |
| `g07_500rows_mixed` | 3007 | 500 | 411 | 50,898 | 41,401 | Mixed 500-row max / `CRLF` | PASS |
| `g08_500rows_max_bytes` | 3008 | 500 | 500 | 1,845,715 | 59,222 | Max row + near-2MB size (`1.76 MiB`) / `QUOTE_ALL` | PASS |
| `g09_40rows_unusual_inv` | 3009 | 40 | 40 | 4,775 | 4,803 | Unusual invoice formats (leading `00` vs `#` -> 13 `PROBABLE_MATCH`, 27 `MATCHED`) | PASS |
| `g10_50rows_100pct_clean` | 3010 | 50 | 50 | 5,224 | 5,287 | 100% match / portal headers | PASS |

---

## 3. Random-Seed Unseen Evaluation

`test_random_seed_unseen_evaluation` generates 5 brand-new datasets per execution using `random.SystemRandom()` across `(5, 25, 80, 150, 250)` rows and mixed profiles/quoting into an isolated temporary directory, comparing the production engine against the independent oracle. All **5/5** matched exact counts, totals (to the exact paisa), item categories, and `file:row` references.
