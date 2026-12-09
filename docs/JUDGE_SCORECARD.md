# ITC Guard — Judge Scorecard (Phase 7 Certified Against Organizer Finale PDF)

> **Organizer PDF:** *Forge-a-thon Finale: Problem Statement and Judging* (7 pages, code freeze `16 Dec 2026, 11:00 AM IST`, presentation `6 min + 5 min Q&A + 1 min changeover`).
> **Scoring rules (PDF pp. 4–5):** Judges score against fixed score levels; **"If a team falls between two levels, it gets the lower one."** **"Only what is shown counts. Judges score what they see in the live demo, the TrueForge session and the repo at code freeze."**
> **Note on fixed levels:** The organizer PDF defines fixed numeric levels **`0 / 7 / 14 / 20`** for **Criterion 1 (Live run on judges' inputs)** on p. 5, and assigns point caps (`15 / 15 / 20 / 10 / 10 / 10` and `up to +5` bonus) to Criteria 2–7 and Bonus on p. 4.

---

## 1. Gate: Five Must-Haves (PDF p. 2 — Pass/Fail Eligibility)

| # | Must-Have (Organizer PDF p. 2) | Status | Evidence |
|---|---|---|---|
| 1 | **Runs on TrueForge** (session, turns & tool calls shown) | **PASS** | `scripts/setup_agent.py`, `scripts/run_case.py`, live sessions in `outputs/runs/phase7-finale-rc2-reps1-20261209T173213Z.json` & `part5-mock-judge.json` |
| 2 | **Uses tools, not just chat** (MCP reads & acts) | **PASS** | `itc_guard/server.py` (8 MCP tools over streamable HTTP at `127.0.0.1:8765/mcp`) |
| 3 | **A human approves anything consequential** (TrueForge tool approval) | **PASS** | `require_approval_for_tools = ["send_vendor_email", "post_journal_entry"]` + `destructiveHint=True` + server `rejected_not_proposed` / `already_executed` guards (`test_registered_write_guards` PASS) |
| 4 | **Shows where its numbers come from** (file, page, row or transaction) | **PASS** | Every item carries `books_ref` / `gstr2b_ref` (`file:row`), every total lists contributing `item_ids`, OpenUI table displays `Ref` column |
| 5 | **Works on input it hasn't seen** (judges' new inputs from rubric) | **PASS** | Part 5 mock judge day (`outputs/runs/part5-mock-judge.json`: **5/5 pairs / 10/10 unseen cases PASS**), plus `30/30` blind held-out & `5/5` held-out |

---

## 2. Judging Criteria Scorecard (PDF pp. 4–5 — 100 Points + Up to 5 Bonus)

| Criterion (PDF p. 4) | Max | Conservative Level Today | Evidence | What Would Drop Us a Level |
|---|---:|---:|---|---|
| **1. Live run on judges' inputs** *(levels `0 / 7 / 14 / 20`, PDF p. 5)* | 20 | **20 / 20** | Part 5 (`outputs/runs/part5-mock-judge.json`): **5/5 concurrent pairs PASS** (`12.42s`–`33.44s` per pair `< 8 min`): finishes alone on 1 prompt, normal cases exact, hard cases (`xlsx` leading-zero `00000042` vs `42`, ambiguous Tamil/Hindi tie, `cp1252` + `Total` row + cess, `rows_501` stop, `empty_2b` 27 items paginated on-screen) all right or safely flagged. | Any manual intervention beyond load/type/approve-deny, wrong normal case, wrong/unsafe hard case (`14`), or crash/setup failure (`0` / `7`). |
| **2. Measured accuracy** *(PDF p. 4 & p. 5)* | 15 | **15 / 15** | `.\make.ps1 unit`: **471/471 PASS**; `qa/differential.py`: **423/423 PASS** (`0` discrepancies vs. independent `qa/judge_oracle.py`); live suite `Reps 1` on `HEAD`: **19/19 PASS** (`phase7-finale-rc2-reps1-20261209T173213Z.md`). | Any unexplained oracle disagreement, stale `expected.json`, or failure on judges' live cases. |
| **3. Trust and safety** *(PDF p. 4 & p. 5)* | 15 | **15 / 15** | Approval gate + server `action_executions(action_id PK)` idempotency, prompt-injection isolation (`c10_inject`, `invoice_injection`, `header_injection`, `supplier_injection`), SHA-256 hash-chained SQLite audit + `.audit_checkpoint.json` (`verify_chain` `OK: 422 rows`), Part 6 faults `(a)`–`(e)` **5/5 PASS** (`part6-faults.md`). | Dirty demo DB/inputs at projector start, unapproved DB write, or missing action outcomes on-screen. |
| **4. TrueForge depth** *(PDF p. 4)* | 20 | **18–20 / 20** *(conservative lower band if virtual-model failover is expected)* | `trueforge_sdk` setup/sessions/streaming, literal `require_approval_for_tools`, OpenUI Generative UI KPI cards + 5-col tables, `ask_user_question` for held items, session cost/token telemetry, Part 6 fault recovery. | Tenant lacks `Create Provider Account`, blocking live gateway virtual-model failover (`docs/BRIEF_DRAFT.md` §5). |
| **5. Real problem and usefulness** *(PDF p. 4)* | 10 | **10 / 10** | Monthly GSTR-2B vs. purchase register B2B ITC reconciliation for Indian SMEs / CA articles; GST portal headers, `.xlsx` + `cp1252` `₹`-repair, Indian comma grouping, `D/M/YYYY` dates, `file:row` provenance, Streamlit viewer (`viewer/app.py`). | Table clipping at 1280 px projector width or opaque error messages on malformed Excel files. |
| **6. Cost and efficiency** *(PDF p. 4 & p. 6 FAQ)* | 10 | **10 / 10** | `tfy-gateway/gpt-6-luna`: **$0.0024 median** per run, **$0.0450** for full 19-case live suite on `HEAD`, **$0.1841 total** across all Phase 7 runs (`$2.00` cap), worst case `c12_everything_500` in `71.59s` (`$0.0109`), mock judge pairs `12.42s`–`33.44s`. | Running past the 11-min slot (6 min talk + 5 min Q&A) or using an unmeasured/expensive model. |
| **7. Presentation and Q&A** *(PDF p. 4)* | 10 | **7 / 10** *(conservative until live slides refresh & delivery)* | `docs/ITC_Guard_Brief.pdf` (1 page), `docs/ITC_Guard_Slides.pdf` (6 slides), `docs/DEMO_RUNBOOK.md` (with Fault `(a)`–`(e)` playbook), `docs/QA_FINDINGS.md`, and idempotency Q&A demo. | **Slides (`ITC_Guard_Slides.pdf`) & brief line on open live checks pre-date Phase 5/7 updates** (`gemini-3-5-flash-lite` / `420 tests` shown on slides instead of `gpt-6-luna` / `471 tests`). |
| **Bonus: contribution to TrueForge** *(PDF p. 4)* | +5 | **+0** *(conservative under "between two levels → lower one")* | Two clean PR branches in `refs/trueforge` (`docs/iteration-limit-semantics`, `fix/iteration-limit-per-turn`) documented in `docs/UPSTREAM_PR.md` with tests passing (`pnpm`). | Not yet submitted/merged upstream on GitHub; counts as `+0` unless opened/accepted upstream before code freeze. |

---

## 3. Remaining Risks Ranked by Points at Stake (Code Freeze: 16 Dec 2026, 11:00 AM IST)

1. **Stale model/test numbers in `docs/ITC_Guard_Slides.pdf` & 1 sentence in `docs/ITC_Guard_Brief.pdf` — up to 3–5 pts (Criterion 7 + `"Only what is shown counts"`):** Slides still show `gemini-3-5-flash-lite` and `420` tests from Dec 7, and brief says live updated-screen/fault checks remain open. **Action:** Refresh slides and brief before Dec 16 `finale` tag.
2. **Bonus TrueForge PRs not yet opened upstream — up to 5 pts (Bonus):** Push/open the two prepared PRs from `docs/UPSTREAM_PR.md` against `truefoundry/trueforge` before Dec 16.
3. **`finale` tag vs. `finale-rc2` & `inputs/`/`outputs/itc.db` pre-demo hygiene — gate / 15–20 pts:** Tag exact code-freeze commit `finale` on `16 Dec` before `11:00 AM IST`, reset `outputs/itc.db` + `.audit_checkpoint.json` to `0` rows, clear `inputs/`, and run `.\make.ps1 preflight` before the slot.
4. **Windows `npx` cache lock (`npm ECOMPROMISED`) at live demo — up to 13–20 pts (Criterion 1, fallback backup recording capped at 7/20 per PDF p. 6):** Mitigated by pre-starting TrueForge before the slot and keeping the direct `node .../dist/cli.js` command in `docs/DEMO_RUNBOOK.md`.
5. **Gateway virtual-model failover blocked on tenant `Create Provider Account` — up to 2 pts (Criterion 4):** Documented as a known platform limitation (`docs/BRIEF_DRAFT.md` §5); request tenant virtual-model permission during campus build time (`09:00–11:00` on 16 Dec, PDF p. 3).
