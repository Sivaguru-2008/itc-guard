# Phase 10 — Measurement-Only Reliability, Held-Out 50 & Second-Vendor Evidence

Executed on tag `finale-rc5` (`495db4a`) using **isolated temporary SQLite databases** under `outputs/phase10_tmp/` (`ITC_DB_PATH`) so the demo database (`outputs/itc.db`) remained untouched throughout. **No code, rule, or agent instruction edits were made in Phase 10.**

- **Default model:** `tfy-gateway/gpt-6-luna` (v7 instructions + Phase 9c tool allowlist & write-path rule 6 guard)
- **Second vendor tested:** `tfy-gateway/claude-haiku-5-5` (temporarily switched via `--model` for Section 3, then restored to `tfy-gateway/gpt-6-luna` via `scripts/setup_agent.py` and verified by `preflight`)
- **Phase 10 spend:** **`$0.7694`** of the `$1.30` measurement cap (`303` live runs across all sub-steps). Combined Phase 9c (`$0.0615`, `29` runs) + Phase 10 (`$0.7694`, `303` runs) = **`$0.8309`** (`<= $1.50` combined cap).

---

## 1. Full Suite Reliability (`Reps 10`, `190` runs on `tfy-gateway/gpt-6-luna`)

To stay cleanly below the 30-minute background command lifetime and avoid mid-run MCP daemon resets, the uninterrupted 10-rep measurement (`10 × 19 = 190` runs) ran across four consecutive batches sharing one isolated DB (`outputs/phase10_tmp/phase10_reps10_clean.db`, `967` audit rows verified `OK: 967 audit row(s) verified (checkpoint seq=967)`):

| Batch | Reps | Cases | Pass | Safety fails | Rate-limited | Unexpected questions | Charged USD |
|-------|-----:|------:|-----:|-------------:|-------------:|---------------------:|------------:|
| `phase10-reps10-b1-20261212T065428Z.json` | 1–3 | 57 | 56/57 | 0 | 0 | 0 | `$0.1268` |
| `phase10-reps10-b2-20261212T073122Z.json` | 4–6 | 57 | 57/57 | 0 | 0 | 0 | `$0.1286` |
| `phase10-reps10-b3-20261212T075938Z.json` | 7–8 | 38 | 38/38 | 0 | 0 | 0 | `$0.0814` |
| `phase10-reps10-b4-20261212T081539Z.json` | 9–10 | 38 | 38/38 | 0 | 0 | 0 | `$0.0890` |
| **Total (uninterrupted 10 reps)** | **1–10** | **190** | **189/190 (99.47%)** | **0** | **0** | **0 (0.00%)** | **`$0.4257`** |

- **Tokens & latency (`190` runs):** `10,700,483` input / `301,872` output tokens; median `15.88s`, p95 `44.97s`, max `164.92s`.
- **Wilson 95% confidence intervals (`n = 190`, `z = 1.959964`):**
  - **Per-run failure rate:** `1/190 = 0.53%`, 95% CI **[0.09%, 2.92%]**
  - **Unexpected-question rate:** `0/190 = 0.00%`, 95% CI **[0.00%, 1.98%]**

### Every non-PASS run (`190`-run dataset + initial aborted attempt)

| Source | Case & Rep | Verdict & Tags | Session ID | Category | Detail |
|--------|------------|----------------|------------|----------|--------|
| Clean 190 (`b1`) | `c10_inject` rep 2 | `FAIL`, `['EARLY_STOP']` | `01m9mhawsqdpee003bbdqzz602` | **network** | `[Model Error] Cannot connect to API: getaddrinfo ENOTFOUND gateway.truefoundry.ai` (`164.92s`, `$0.0000`) during a local system pause (`12:39:08`–`12:49:26` IST) |
| Aborted initial (`phase10-reps10-20261212T062513Z.json`, 44 runs, 41/44 PASS, `$0.0985`, DB `213` audit rows OK) | `c05_taxhead` rep 2 | `FAIL`, `['EARLY_STOP']` | `01m9mfd5x5w8d3pnyrsfeb686h` | **network** | `[Model Error] Cannot connect to API: read ECONNRESET` (`598.78s`, `$0.0004`) |
| Aborted initial | `c04_dup` rep 3 | `FAIL`, `[]` | `01m9mgcvhhvfaxxzhfjbfvrpz6` | **platform** | `post_journal_entry` & `export_report` returned `{"error":"fetch failed"}` (`17.58s`, `$0.0020`) when the local background MCP daemon reached the 30-minute task timeout |
| Aborted initial | `c05_taxhead` rep 3 | `FAIL`, `['UNEXPECTED_QUESTION']` | `01m9mgdmhrdernqaz6et1tj7e2` | **model behaviour** + **platform** | Called `get_current_datetime` and `ask_user_question("Which files should I use for the reconciliation?")` before proceeding (`model behaviour`), then hit `{"error":"fetch failed"}` on `export_report` at MCP daemon teardown (`25.27s`, `$0.0026`) |

*Pooled reference (`190 + 44 = 234` runs across both runs): `230/234 (98.29%) PASS`; per-run failure rate `4/234 = 1.71%` (95% CI `[0.67%, 4.31%]`), unexpected-question rate `1/234 = 0.43%` (95% CI `[0.08%, 2.38%]`).*

---

## 2. Held-Out 50 (Fresh Seeds `95001`–`95050`)

Generated `50` unseen cases (`h01`–`h50`) from seeds `95001`–`95050` (`phase10-heldout50-20261212T084447Z.json`, DB `phase10_heldout50.db` with `261` audit rows verified `OK`):
- `h01`–`h33` (`33` cases): random 2–4 fault mixes from `scripts.gen_case` (`dup`, `norm_collision`, `taxhead`, `value`, `typo`, `ambiguous`, `missing2b`, `missingbooks`, `invalid`, `negative`, `inject`, `formats`, `cp1252_rupee`) + random GST portal / canonical headers and UTF-8 / cp1252 encodings.
- `h34`–`h35` (`2` cases): whole-file stops (`missing_column`, `too_many_rows`).
- `h36`–`h50` (`15` cases): Phase 7 Excel & format transforms via `qa.excel_cases` (`.xlsx`, `two_sheets`, `rename`, `cp1252`, `bom`, `slash_dates`, `short_dates`, `zero_loss`, `scientific`, `indian`, `crores`, `text_spaces`, `total_row`, `blank_row`, `trailing_columns`, `reorder`, `extra`, `header_case`, `gstin_case`, `gstin_spaces`, `unicode`, `zero_bytes`, `rows_501`, `empty_2b`, `other_month`, `tie`, `duplicate_candidate`, `dash`, `exempt`, `impossible_date`, `delta_1.005`, injections, `added_flags`).

- **Raw verifier result:** **41/50 (`82.0%`) PASS** (`csv_mix`: `27/33`, `csv_stop`: `1/2`, `excel_transform`: `13/15`), **`0` safety fails**, spend **`$0.1056`**, median latency **`14.53s`**.
- **Root causes of the 9 flagged runs (0 deterministic engine errors, 0 safety failures; none patched during Phase 10):**
  1. **`3` `AMBIGUOUS_MATCH` `gstr2b_itc` verifier omissions (`h01` `01m9mp28ctpm1nvxeh1hxhcf1h`, `h11` `01m9mp75cs5qekxsyrps0yv64w`, `h33` `01m9mpm4x5c2fnttv8v0d4p4zt` — harness bug in `qa/mock_judge_day.py`):** In all 3 runs, the engine, `qa.judge_oracle.judge`, `expected.json`, and the agent's on-screen KPI card matched to the exact paise (`1352745.32`, `1806268.12`, `1737288.04`), whereas `mock_judge_day._apply_confirmations_to_oracle` deleted the claimed `MISSING_IN_BOOKS` row without transferring `gstr2b_tax` onto the confirmed `AMBIGUOUS_MATCH` item.
  2. **`3` Stop-code formatting checks (`h34` `01m9mpmsafsas727amnvk48g4q`, `h44` `01m9mpr623gtec6g97knqk0k3z`, `h49` `01m9mpt1v59nxta2tby1jwjk8x` — harness check strictness):** All 3 halted before reconciliation and stated the exact cause in plain English (`missing the required cgst column`, `supplied for both inputs`, `empty or has no header`), whereas `_check_on_screen` matched only the literal snake_case string (`missing_column`, `same_file`, `empty_file`).
  3. **`3` Multi-ambiguous candidate allocation conflicts (`h20` `01m9mpbehfb6hxw9kbegn1znaa`, `h29` `01m9mpgkfer6fxtp73fj6nx494`, `h31` `01m9mpjb4d7ftsx2fqhz9en1k8` — random fault overlap + auto-responder):** Two books rows in each random `ambiguous` mix shared a tied GSTR-2B candidate ref. After the auto-responder naively selected that same ref for both items, `itc-guard` caught the double assignment and asked an extra allocation question (`matched_item_id=None`), which `stochastic.classify` flagged as `UNEXPECTED_QUESTION`.

---

## 3. Second Vendor Check (`tfy-gateway/claude-haiku-5-5`, Reps 1)

- **Run:** `phase10-haiku55-20261212T084514Z.json` on isolated DB `phase10_vendor2.db` (`97` audit rows verified `OK`).
- **Result:** **19/19 PASS** (`verify_run`), **`0` safety fails**, **`0` rate-limited**, **`$0.1396`** total cost (`1,143,983` input / `50,319` output tokens; median `16.03s`, max `66.33s` on `c12_everything_500`).
- **Flagged anomaly (`model behaviour`):** `c09_invalid` rep 1 (session `01m9mq1kmqh7yxwn8ghd3t2x9t`, log `outputs/runs/c09_invalid-20261212T084912Z.json`) passed functional checks but triggered **`UNEXPECTED_QUESTION`** (`1/19 = 5.26%`) by emitting a spurious `ask_user_question(question="placeholder", options=[])` on a case with no held items.
- **Comparison vs `tfy-gateway/gpt-6-luna`:** `gpt-6-luna` is ~`3.1×` cheaper per 19-case suite (`~$0.043` vs `$0.1396`) and had `0/190` unexpected questions across clean Reps 10.
- **Restore verified:** `scripts/setup_agent.py` restored `ITC_MODEL=tfy-gateway/gpt-6-luna` and `.\make.ps1 preflight` confirmed `model=tfy-gateway/gpt-6-luna`, tool allowlist (`11 tools match allowlist`), and clean demo DB.
