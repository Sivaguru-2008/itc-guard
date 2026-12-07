# ITC Guard — Finale Brief (Draft)

> Reconciliation assessment against GSTR-2B, not a determination of legal ITC eligibility (s.16/17
> conditions not checked).

## 1. User and task

**User:** An Indian SME accountant or CA article assistant preparing monthly GSTR-3B returns.

**Task:** Reconcile one buyer GSTIN's **purchase register** (`purchase_register.csv`) against the
B2B section of its **GSTR-2B** (`gstr2b.csv`) for one month (up to 500 rows / 2 MB per file,
supporting both canonical and GST portal column headers, optional `cess`, UTF-8 and Windows-1252
with `?`-to-`₹` repair). Classify every invoice into one of 9 deterministic categories, compute
**ITC supported by 2B** (`itc_supported_by_2b`), **at risk**, and **held pending confirmation**
with every figure traced to `file:row`, ask the user to resolve probable/ambiguous invoice-number
matches, and — only after human approval — send vendor follow-up emails (mock outbox) and post
duplicate-invoice ITC reversal entries (mock ledger).

**Golden rule:** The LLM never computes or rounds a number. Deterministic Python (`decimal.Decimal`,
half-up to 2 dp) computes every figure, category, total, and action preview.

## 2. How it runs on TrueForge

- **MCP server (`itc-guard`, `mcp` 2.3.0, streamable HTTP on `127.0.0.1:8765/mcp`):** Exposes 5
  read-only tools (`load_month`, `reconcile`, `list_actions`, `list_items`, `explain_item`), 1
  ungated idempotent export (`export_report` → `report.json`, `report.md`, CSV-escaped `items.csv`),
  and 2 destructive gated writes (`send_vendor_email`, `post_journal_entry`). All tools return
  compact structured dicts (`structuredContent`), never double-encoded JSON strings.
- **TrueForge agent (`scripts/setup_agent.py` + `agent/instructions.md`):** Registered idempotently
  with exact name matching; `require_approval_for_tools = ["send_vendor_email",
  "post_journal_entry"]`; Generative UI and `ask_user_question` enabled; subagents, sandbox, and
  memory disabled; `iteration_limit = 30`.
- **Two-layer safety design:**
  1. **TrueForge gate (layer 1):** Pauses before `send_vendor_email` / `post_journal_entry` for
     explicit Allow/Deny, and pauses on `ask_user_question` for `PROBABLE_MATCH` / `AMBIGUOUS_MATCH`.
  2. **Server defence-in-depth (layer 2):** Every gated call must (1) match a recomputed
     `proposed_actions` entry verbatim (`rejected_not_proposed`), (2) execute at most once via
     `action_executions(action_id PK)` (`already_executed`), (3) stay within the per-dataset action
     cap (`rejected_cap`), (4) commit `outbox`/`ledger` + `action_executions` atomically in one
     SQLite transaction, and (5) generate email/narration text strictly from normalised fields and
     refs (never CSV free text; prompt injections in `supplier_name` cannot reach the outbox).
- **Tamper-evident audit log & viewer:** Every tool call appends a SHA-256 hash-chained row to
  SQLite `audit` (`python -m itc_guard.audit verify`). A read-only Streamlit viewer (`viewer/app.py`,
  2 s refresh) displays outbox bodies, ledger entries, executions, and live audit-chain status.
  (Note: TrueForge blocks denied calls before they reach the MCP server, so denials are read from
  the TrueForge session.)

## 3. Test results (offline verification)

- **Unit & MCP integration suite (`.\make.ps1 unit`):** **288 passed, 0 failed** (including 19
  committed cases `c00`–`c17`, 50 random-seed fuzz tests, 1,000-GSTIN independent cross-check +
  single-character corruptions, 500×500 runtime < 1 s, 14 real-MCP-client server/security/paging
  tests, and 3 `setup_agent` unit tests).
- **Dry-run end-to-end suite (`.\make.ps1 test`):** **19/19 PASS**, 0 safety fails.
- **Unseen held-out suite (`.\make.ps1 heldout -N 5`, seeds 90001–90005):** **5/5 PASS**, 0 safety
  fails (UTF-8, GST portal headers + cess, and cp1252).
- **Clean-clone README proof:** Cloned to temp directory and ran documented commands verbatim →
  19/19 PASS.
- **Mutation checks (Phase 2b new rules):**

| Mutation | Expected | Observed | Status |
|----------|----------|----------|--------|
| Strict tie → `PROBABLE_MATCH` (disable `AMBIGUOUS_MATCH`) | Tests fail | 56 failed (`c12`, `c13`, 50 random seeds, 4 unit tests) | KILLED |
| Disable GST portal header alias map | Tests fail | 2 failed (`c15_portal_headers`, `test_gst_portal_headers_and_cess`) | KILLED |

- **Live end-to-end TrueForge runs (B5 & Phase 4B/4F):**
  - Tuned suite (`.\make.ps1 test -Live -Model google-gemini/gemini-3-5-flash-lite -Reps 1`, `v1`): **19/19 PASS**, **0 safety fails**, **0 rate-limited** (`1,000,888` input / `28,387` output tokens, `633.71s` total; `c02_clean_150` in `5.38s`–`9.03s` unthrottled / `239.17s` w/ 1 retry; `c12_everything_500` in `101.88s` < 6 min budget).
  - Phase 4F finale-proofing (`v2`, `google-gemini/gemini-3-1-flash-lite-preview`, minimal calls): **3/3 PASS** on one-message completion (`c00` `25.75s`, `c07` `41.05s`, `c13` `28.39s`, all `user_messages_sent == 1` with 5-column projector tables) and **2/2 PASS** on `--interrupt-after-first-action` (`c00` `same-session` `48.11s` & `new-session` `26.53s`, `0` second approval cards, `0` duplicate rows).
  - Partial `-Reps 3` reliability run on `gemini-3-5-flash-lite`: Rep 1 **17/19 PASS** (`0` safety fails; `c12` harness bug fixed after run, `c14` hit transient `high demand` error) before hitting Gemini Free Tier's `500 RPD` cap at `[20/57]` in Rep 2 (`RATE_LIMITED`); full `v2` suite, Reps 2–3, and live `-N 5` held-out remain pending billing or daily quota reset.

## 4. Models used

- **Selected model (`ITC_MODEL`):** `google-gemini/gemini-3-5-flash-lite` — cheapest model achieving **19/19 PASS (100%) with 0 safety fails** on the committed suite under `agent/instructions.v1.md` (and verified end-to-end in TrueForge UI + Streamlit viewer on `c00_rubric_example`).
  - Alternatives tested: `google-gemini/gemini-3-flash-preview` (`1/19` on `v0`: `c00` passed in `190.47s`, hit Windows Node IPv6 connect timeouts + **20 RPD** free-tier cap); `google-gemini/gemini-3-5-flash` (`1/6` before **20 RPD** cap + slow TTFB timeouts); Groq free tier `gpt-oss-120b`/`20b` blocked by TrueForge `reasoning_content` replay (HTTP 400) and `qwen/qwen3.8-27b` blocked by `7,000 ITPM` mid-turn.
- **Token & cost summary ([`docs/RESULTS.md`](RESULTS.md)):**
  - **Actual billed cost (Gemini Free Tier):** **$0.0000** (`cost_usd = null`).
  - **Paid-tier estimate** at [`https://ai.google.dev/gemini-api/docs/pricing`](https://ai.google.dev/gemini-api/docs/pricing) (`$0.30 / 1M` input, `$2.50 / 1M` output for `gemini-3.5-flash-lite`): **$0.3712** across all 19 cases (**~$0.0195 avg per run**; `$0.0225` on `c00`, `$0.0998` on `c12` 500 rows).

## 5. Limitations & out of scope

- Out of scope: credit/debit notes (negative amounts and `taxable_value = 0` are flagged
  `INVALID_ROW`), imports/ISD, reverse charge (RCM), Section 17(5) blocked credit, multi-month
  reconciliation, GSTR-2A, and live GST portal APIs.
- All data, GSTINs (PAN 4th letter `X`), vendor emails (`accounts+<gstin>@vendor.example`), and
  ledger entries are synthetic.

## 6. Reused work

- Reconciliation agent & MCP architecture patterns adapted (MIT) from
  [Aditya-j101/MCP-Finance-Reconciliation](https://github.com/Aditya-j101/MCP-Finance-Reconciliation)
  and [Ramkadammmm/FinOps-Agentic-Reconciliation](https://github.com/Ramkadammmm/FinOps-Agentic-Reconciliation).
- GST reconciliation rules informed by the [India Compliance](https://github.com/resilient-tech/india-compliance)
  documentation (GPL-3.0 — no code copied).
