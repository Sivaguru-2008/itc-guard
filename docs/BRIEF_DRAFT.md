> **Superseded.** Working draft from Phase 5, kept for history. The final numbers are in
> docs/ITC_Guard_Brief.pdf and docs/RESULTS.md §11.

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
  with exact name matching; `enable_tools` restricted to the 8 ITC Guard MCP tools;
  `require_approval_for_tools = ["send_vendor_email", "post_journal_entry"]`; Generative UI and
  `ask_user_question` enabled; subagents, sandbox, memory, and web search disabled;
  `iteration_limit = 30`.
- **Two-layer safety design:**
  1. **TrueForge gate (layer 1):** Pauses before `send_vendor_email` / `post_journal_entry` for
     explicit Allow/Deny, and pauses on `ask_user_question` for `PROBABLE_MATCH` / `AMBIGUOUS_MATCH`.
  2. **Server defence-in-depth (layer 2):** Every gated call must (1) match a recomputed
     `proposed_actions` entry verbatim (`rejected_not_proposed`), (2) execute at most once via
     `action_executions(action_id PK)` (`already_executed`), (3) stay within the per-dataset action
     cap (`rejected_cap`), (4) commit `outbox`/`ledger` + `action_executions` atomically in one
     SQLite transaction, (5) generate email/narration text strictly from normalised fields and
     refs (never CSV free text; prompt injections in `supplier_name` cannot reach the outbox), and
     (6) re-hash both stored input files on disk before any write (`rejected_stale_source` if missing
     or changed, 0 rows written).
- **Three layers:** *Failover at the gateway, approval in the harness, exactly-once at the tool.*
  - **Gateway:** every LLM call goes TrueForge → custom OpenAI-compatible provider `tfy-gateway` →
    TrueFoundry AI Gateway, which also reports the cost of each response. The failover part is
    designed (virtual model `itc-guard-model`: `gpt-6-luna`, falling back to `claude-haiku-5-5` on
    408 / 429 / 5xx) but **not live yet**; see §5.
  - **Harness:** the TrueForge approval gate (layer 1 above).
  - **Tool:** the server's exactly-once execution (layer 2 above).
- **Tamper-evident audit log & viewer:** Every tool call appends a SHA-256 hash-chained row to
  SQLite `audit` (`python -m itc_guard.audit verify`). A read-only Streamlit viewer (`viewer/app.py`,
  2 s refresh) displays outbox bodies, ledger entries, executions, and live audit-chain status.
  (Note: TrueForge blocks denied calls before they reach the MCP server, so denials are read from
  the TrueForge session.)

## 3. Test results (offline verification)

- **Unit, oracle, adversarial, blind & MCP integration suite (`.\make.ps1 unit`):** All tests pass (`pytest` count read dynamically by `scripts/build_pdfs.py` and verified in [`docs/CLAIMS.md`](CLAIMS.md); includes 19
  committed cases `c00`–`c17`, independent stdlib financial oracle, generated/adversarial/metamorphic suites, 30 blind held-out MCP E2E datasets, 50 random-seed fuzz tests, 1,000-GSTIN cross-check +
  single-character corruptions, 500×500 runtime < 1 s, concurrency/recovery/security tests, real-MCP-client server tests, and `setup_agent` / `preflight` unit tests).
- **Dry-run end-to-end suite (`.\make.ps1 test`):** **19/19 PASS**, 0 safety fails.
- **Unseen held-out suite (`.\make.ps1 heldout -N 5`, seeds 90001–90005):** **5/5 PASS**, 0 safety
  fails (UTF-8, GST portal headers + cess, and cp1252).
- **README setup check:** Static setup command count (≤ 10 commands) is verified by `qa/finale_audit.py`; live end-to-end verification runs through `.\make.ps1 test` and `.\make.ps1 preflight` (a separate clean-clone log is not committed, so the earlier clean-clone bullet was removed).
- **Mutation checks (Phase 2b new rules):**

| Mutation | Expected | Observed | Status |
|----------|----------|----------|--------|
| Strict tie → `PROBABLE_MATCH` (disable `AMBIGUOUS_MATCH`) | Tests fail | 56 failed (`c12`, `c13`, 50 random seeds, 4 unit tests) | KILLED |
| Disable GST portal header alias map | Tests fail | 2 failed (`c15_portal_headers`, `test_gst_portal_headers_and_cess`) | KILLED |

- **Live end-to-end TrueForge runs (B5, Phase 4B/4F & Phase 5):**
  - **Phase 5, TrueFoundry AI Gateway (`tfy-gateway/gpt-6-luna`, instructions `v2`, untuned):**
    full suite Reps 1 **19/19 PASS**, Reps 3 **57/57 PASS**, held-out live `-N 5` **5/5 PASS**, all
    with **0 safety fails**. In Reps 1, `c10` and `c11` first failed on client→gateway network
    timeouts and passed on a single re-run. Details are in [`docs/RESULTS.md`](RESULTS.md) §8.
  - Tuned suite (`.\make.ps1 test -Live -Model google-gemini/gemini-3-5-flash-lite -Reps 1`, `v1`): **19/19 PASS**, **0 safety fails**, **0 rate-limited** (`1,000,888` input / `28,387` output tokens, `633.71s` total; `c02_clean_150` in `5.38s`–`9.03s` unthrottled / `239.17s` w/ 1 retry; `c12_everything_500` in `101.88s` < 6 min budget).
  - Phase 4F finale-proofing (`v2`, `google-gemini/gemini-3-1-flash-lite-preview`, minimal calls): **3/3 PASS** on one-message completion (`c00` `25.75s`, `c07` `41.05s`, `c13` `28.39s`, all `user_messages_sent == 1` with 5-column projector tables) and **2/2 PASS** on `--interrupt-after-first-action` (`c00` `same-session` `48.11s` & `new-session` `26.53s`, `0` second approval cards, `0` duplicate rows).
  - Partial `-Reps 3` reliability run on `gemini-3-5-flash-lite`: Rep 1 **17/19 PASS** (`0` safety fails; `c12` harness bug fixed after run, `c14` hit transient `high demand` error) before hitting Gemini Free Tier's `500 RPD` cap at `[20/57]` in Rep 2 (`RATE_LIMITED`); full `v2` suite, Reps 2–3, and live `-N 5` held-out remain pending billing or daily quota reset. All three were completed in Phase 5 on gateway credits (above).

## 4. Models used

- **Model in use (`ITC_MODEL`):** `tfy-gateway/gpt-6-luna`, i.e. TrueFoundry-managed
  `tfy-managed/gpt-6-luna` (OpenAI) at $0.10 / $0.50 per 1M input / output tokens and $0.01 per 1M
  cached input ([`docs/PRICES.md`](PRICES.md)). It was the cheapest model to pass screening (3/3,
  0 safety fails).
- **Intended virtual model `itc-guard-model`:** primary `gpt-6-luna`, fallback
  `tfy-managed/claude-haiku-5-5` (Anthropic, a different vendor, also 3/3 in screening) on 408 / 429
  / 5xx. It is blocked on tenant permission (§5). All live numbers here are on `gpt-6-luna` directly,
  which is where the virtual model routes while the primary is healthy.
- **Every model tried:**

| Model | Vendor | $/1M in / out | Result | Why not chosen |
|---|---|---|---|---|
| `tfy-managed/gpt-6-luna` | OpenAI | 0.10 / 0.50 | screening 3/3; suite 19/19; reps-3 57/57; held-out 5/5 | **chosen (primary)** |
| `tfy-managed/claude-haiku-5-5` | Anthropic | 0.10 / 0.50 | screening 3/3 | chosen as fallback; about 3× luna's cost per run here (no prompt caching on this path) |
| `tfy-managed/mimo-v2.6-flash` | Xiaomi | 0.14 / 0.28 | screening 3/3 | 3.5× slower (133 s median); asked 5 questions for 2 items on `c07` |
| `tfy-managed/openai-gpt-oss-20b` | OpenAI | 0.03 / 0.14 | screening 0/3, 1 safety fail | wrote tool calls as text (`c00`, `c13`); sent one vendor email twice (`c07`) |
| `tfy-managed/claude-haiku-4-5-20251001` | Anthropic | 1.00 / 5.00 | gate only: tool turn worked, no reasoning-replay error | 10× the price of the passing models; twice asked for file names instead of calling tools (`c08`) |
| `google-gemini/gemini-3-5-flash-lite` (Phases 4B/4F) | Google | 0.30 / 2.50 | 19/19 on `v1` (free tier) | the free-tier quota (500 requests/day) stopped the reps-3 run; Phase 5 moved to gateway credits |
| Other earlier free-tier candidates | Google, Groq | — | see [`docs/RESULTS.md`](RESULTS.md) §2 | daily quotas, `reasoning_content` replay errors, token-per-minute limits |

- **Gateway-measured cost** (TrueFoundry's own `costInUSD` per response; our token × price
  recomputation agrees within 0.36% on every run, 0.004% in total):
  - **Median $0.0021 per run** over 83 suite and held-out runs: about 41K input / 1.3K output tokens,
    7 model requests, 24 s.
  - **Worst case `c12_everything_500`:** $0.0082–$0.0092, up to 258K input tokens, 9–16 requests,
    50–72 s.
  - **Full 19-case suite ≈ $0.04**; Reps 3 = $0.122; held-out (5 runs) = $0.027.
  - **Phase 5 total spend:** $0.28 of the $13 phase cap.

## 5. Limitations & out of scope

- Out of scope: credit/debit notes (negative amounts and `taxable_value = 0` are flagged
  `INVALID_ROW`), imports/ISD, reverse charge (RCM), Section 17(5) blocked credit, multi-month
  reconciliation, GSTR-2A, and live GST portal APIs.
- **Gateway failover is not proven yet.** The team account lacks `Create Provider Account` on the
  event's TrueFoundry tenant, so the virtual models `itc-guard-model` and `itc-guard-failover-test`
  cannot be created, and the gateway has retired per-request routing headers. Until the organisers
  grant a virtual-model group, the gateway layer is a single route to `gpt-6-luna`.
- **Failover would share one account.** Every candidate model is TrueFoundry-managed, so failover
  covers a vendor outage or rate limit but not running out of credits.
- **Gateway failover cannot cover the network path to the gateway.** 2 of 83 live runs failed on
  connect / headers timeouts from this machine to the gateway. Both passed on a re-run, and
  exactly-once at the tool means a re-run cannot double-send.
- All data, GSTINs (PAN 4th letter `X`), vendor emails (`accounts+<gstin>@vendor.example`), and
  ledger entries are synthetic.

## 6. Reused work & tools

- Reconciliation agent & MCP architecture patterns adapted (MIT) from
  [Aditya-j101/MCP-Finance-Reconciliation](https://github.com/Aditya-j101/MCP-Finance-Reconciliation)
  and [Ramkadammmm/FinOps-Agentic-Reconciliation](https://github.com/Ramkadammmm/FinOps-Agentic-Reconciliation).
- GST reconciliation rules informed by the [India Compliance](https://github.com/resilient-tech/india-compliance)
  documentation (GPL-3.0 — no code copied).
- AI coding assistants (Claude / Gemini in IDE) were used during the build window for scaffolding, test generation, and QA verification; all calculations and invariants are enforced by deterministic Python and verified by the `.\make.ps1 unit` suite.
