# ITC Guard — Performance, Reliability & Cost Report (Phase 9)

**Deterministic Benchmark Scope:** 5 repetitions per dataset size (unbiased wall-clock timing via `time.perf_counter()` + separate 1-pass `tracemalloc` peak memory measurement) on [`tests/generated/`](../../tests/generated/) plus a synthetic worst-case single-GSTIN 500×500 quadratic test.  
**Live Model Re-Benchmarking:** **BLOCKED** during QA execution due to Gemini Free Tier `500 RPD` daily quota exhaustion (`HTTP 429`, retry ~4h48m). Historical pre-QA live measurements from [`docs/RESULTS.md`](../../docs/RESULTS.md) are cited separately as baseline reference only.

---

## 1. Deterministic Engine & Export Benchmarks (Measured in QA)

| Dataset | Rows (Reg / 2B) | Parse Avg (ms) | Reconcile Avg (ms) | Export Avg (ms) | Total Avg (ms) | Worst Observed (ms) | Peak Memory (MiB) |
|---------|----------------:|---------------:|-------------------:|----------------:|---------------:|--------------------:|------------------:|
| `1_row` (`g01`) | 1 / 1 | 0.54 | 0.05 | 0.14 | 0.73 | 1.20 | 0.14 |
| `5_rows` (`g02`) | 5 / 3 | 0.95 | 0.13 | 0.31 | 1.40 | 1.61 | 0.15 |
| `25_rows` (`g03`) | 25 / 22 | 2.03 | 0.34 | 0.72 | 3.08 | 3.28 | 0.23 |
| `100_rows` (`g04`) | 100 / 33 | 5.05 | 0.88 | 2.85 | 8.78 | 10.84 | 0.58 |
| `150_rows` (`g05`) | 150 / 83 | 9.28 | 1.77 | 3.92 | 14.97 | 17.37 | 0.93 |
| `250_rows` (`g06`) | 250 / 204 | 15.84 | 2.98 | 6.37 | 25.19 | 28.53 | 1.71 |
| `500_rows_mixed` (`g07`) | 500 / 411 | 35.38 | 7.26 | 13.11 | 55.75 | 64.84 | 3.44 |
| `500_rows_1.8MB` (`g08`) | 500 / 500 | 177.19 | 7.58 | 12.51 | 197.28 | 214.51 | 14.33 |
| `500_worst_1gstin` (250k pairs) | 500 / 500 | 53.76 | 1,191.49 | 25.51 | 1,270.76 | 1,290.95 | 3.91 |

**Key Finding:** Typical 500-row datasets execute in **~56 ms** (`< 65 ms` worst, `3.44 MiB`), and near-max 1.76 MiB payloads take **~197 ms** (`14.33 MiB`). However, an adversarial dataset with **500 unmatched books + 500 unmatched 2B rows on a single GSTIN with identical amounts** triggers `250,000` `_probable_candidate()` checks (`O(N²)` within one GSTIN), taking **1.27 s** avg (`1.29 s` max), slightly above the `1.0 s` typical-case target in `tests/test_timing.py`.

---

## 2. Live Model Reliability, Token Usage & Cost (Status: BLOCKED for Live QA; Historical Baseline Cited)

- **QA Live Execution Status:** **BLOCKED** (`HTTP 429` daily quota limit `500 RPD` on `gemini-3.5-flash-lite`; external `:8765` MCP daemon also exited mid-suite).
- **Resilience Logic Verified Offline (`tests/test_runner_rate_limit.py`, 3/3 passed):**
  - Detects HTTP `429`, `rate_limit_exceeded`, `too many requests`, and `per day` daily-quota errors (aborting retries cleanly on daily limits instead of sleeping hours).
  - Parses `Retry-After` and provider `"Please try again in XmYs"` durations accurately.
  - Note: TrueForge itself sets `maxRetries: 0` internally, so mid-turn 429s fail the turn and are retried at the outer runner level (`_run_live_with_backoff`, max 4 tries).
- **Historical Pre-QA Live Baseline (`docs/RESULTS.md`, `google-gemini/gemini-3-5-flash-lite` w/ `v1` instructions, 19 cases):**
  - **Billed Free-Tier Cost:** `$0.0000` (`cost_usd = null`).
  - **Estimated Paid-Tier Equivalent** (at documented Gemini Developer API pricing `$0.30 / 1M` input, `$2.50 / 1M` output): **`$0.3712`** across 19 cases (**`$0.0195` avg/run**; `1,000,888` input / `28,387` output tokens; `633.71 s` total, `33.35 s` avg; `3` rate-limit retries).
  - **150-row (`c02_clean_150`):** `5.38 s`–`9.03 s` unthrottled (`239.17 s` outlier with 1 rate-limit retry), `$0.0143` est.
  - **500-row (`c12_everything_500`):** `81.00 s`–`101.88 s` (`< 6 min` budget), `$0.0998` est.
  - **Reliability Risk Observed in Historical `-Reps 3`:** Hit `500 RPD` free-tier cap during Rep 2 (`[20/57]`), and `c14` Rep 1 hit a transient `[Model Error] This model is currently experiencing high demand`. Free-tier daily quota is unsuitable for repeated multi-rep finale testing without a paid-tier key.
