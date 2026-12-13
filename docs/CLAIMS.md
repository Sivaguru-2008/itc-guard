# ITC Guard — Claim-to-Evidence Register

Every safety, accuracy, and cost claim in the brief (`docs/ITC_Guard_Brief.pdf`, `docs/BRIEF_DRAFT.md`), slides (`docs/ITC_Guard_Slides.pdf`), and `README.md` is mapped below to its verifying code, unit test, red-team scenario, or committed run log.

---

## 1. Accuracy & Determinism Claims

| Claim | Source | Proof (Code / Test / Log) |
|---|---|---|
| **LLM never computes or rounds a number; Python (`Decimal`, half-up 2 dp) computes every figure, category, total, and preview** | Brief, Slides (2–3), `BRIEF_DRAFT.md` §1 | `itc_guard/normalise.py` (`money`, `aggregate_precision`), `itc_guard/rules.py`, `itc_guard/engine.py`, `itc_guard/store.py` (`compute_proposed_actions`), `agent/instructions.md` (Hard rule 1). |
| **9 ordered rules (first match wins), ₹1.00 tolerance, GSTIN mod-36 check digit, probable/ambiguous held** | Brief, Slides (2–3), `README.md` | `itc_guard/gstin.py`, `itc_guard/rules.py`, `tests/test_gstin.py` (1,000-GSTIN cross-check + single-char corruptions), `tests/test_rules.py`, `tests/test_cases.py` (`c00`–`c17`), `tests/test_random.py` (50 random seeds). |
| **Every figure traced to `file:row`; every total lists the `item_ids` it sums** | Brief, Slides (1–2), `README.md` | `itc_guard/engine.py`, `itc_guard/report.py`, `qa/finale_audit.py::traced_figures`, `tests/test_cases.py`, `tests/oracle/test_financial_correctness.py`. |
| **100% agreement with independent stdlib financial oracle** | Brief, Slides (4) | `qa/differential.py`, `tests/oracle/test_financial_correctness.py`, `docs/evidence/phase8-differential.json` (`115/115`, 0 differences). |
| **CSV & Excel (first worksheet, native dates/numbers, portal headers, cp1252 `?`→`₹`, whole-file stops)** | Brief, Slide 1, `README.md` | `itc_guard/validate.py`, `tests/test_phase7.py`, `tests/test_normalise.py`, `tests/test_adversarial_edge_cases.py`, `qa/redteam.py` (`RT-06`). |
| **Blind held-out, metamorphic, and 500×500 (< 1 s) checks** | `BRIEF_DRAFT.md` §3, Slides | `tests/test_blind_evaluation.py` (30 blind datasets), `tests/test_metamorphic.py`, `tests/test_timing.py` (`500×500 < 1s`). |
| **Not a legal ITC eligibility determination (s.16/17 not checked); out-of-scope rules** | Brief, Slide 1, `README.md` | `itc_guard/report.py::REPORT_DISCLAIMER`, `itc_guard/rules.py` (Rule 1 rejects negative amounts / `taxable_value = 0`), `agent/instructions.md`. |

---

## 2. Safety, Gate & Tamper-Evidence Claims

| Claim | Source | Proof (Code / Test / Log) |
|---|---|---|
| **TrueForge human approval gate before `send_vendor_email` and `post_journal_entry`** | Brief, Slides (2–3), `README.md` | `scripts/setup_agent.py` (`GATED_TOOLS`, `require_approval_for_tools`), `itc_guard/server.py` (`ToolAnnotations(destructive_hint=True)`), `qa/finale_audit.py`, `scripts/preflight.py`. |
| **Agent tool allowlist & unneeded built-ins disabled (`web_search`, `memory`, `sandbox`, `dynamic_sub_agents`)** | `BRIEF_DRAFT.md` §2, `scripts/setup_agent.py` | `scripts/setup_agent.py` (`ALLOWED_MCP_TOOLS`, `config`), `scripts/preflight.py::check_agent_tool_allowlist`, `tests/test_setup_agent.py`, `tests/test_preflight.py`. Note: `get_current_datetime` is mounted unconditionally by TrueForge `0.189.0` (`refs/trueforge/packages/trueforge-core/src/agent-session/builtinsFromSpec.ts:33`; pinned build `tools/trueforge/node_modules/@truefoundry/trueforge-core/dist/agent-session/builtinsFromSpec.js:37`) and cannot be disabled; it is guarded only by instructions (`agent/instructions.md:18`: never before `load_month`), which the model ignored in 21/50 Phase 10 held-out sessions (clock only, no figure depends on it; `docs/evidence/reliability.md` §2b). `get_openui_instructions` is mounted by `generative_ui: true` (`OpenUI.ts:328`). |
| **Read-only supplier prioritization (`rank_suppliers` + `suppliers.csv`) ranks by `Decimal` ITC at risk with server-templated explanations, ties broken by GSTIN, and total equality asserted against `totals.at_risk`** | Phase 12, `README.md` ("What you see") | `itc_guard/report.py::build_supplier_ranking`, `itc_guard/server.py::rank_suppliers`, `qa/judge_oracle.py`, `qa/differential.py` (423/423, 0 disagreements), `tests/test_suppliers_audit.py` (`test_rank_suppliers_c00_rubric_example_and_templates`, `test_rank_suppliers_sorting_tie_break_and_blank_name`, `test_rank_suppliers_totals_match_all_committed_cases`, `test_rank_suppliers_all_matched_and_unknown_dataset`, `test_rank_suppliers_prompt_injection_and_formula_escape_and_readonly`, `test_rank_suppliers_totals_mismatch_returns_error`, `test_rank_suppliers_rejected_action_status`). |
| **Read-only audit verification (`verify_audit`) wraps `verify_chain` + external checkpoint check with zero DB writes and reports intact status or exact broken location** | Phase 12, `README.md` ("What you see") | `itc_guard/audit.py::verify_audit_status`, `itc_guard/server.py::verify_audit`, `viewer/app.py::top_bar`, `tests/test_suppliers_audit.py` (`test_verify_audit_intact_tampered_and_readonly`, `test_verify_audit_deleted_checkpoint_broken`, `test_viewer_renders_suppliers_table_and_audit_badges`). |
| **One GSTR-2B row is never confirmed for two items (double assignment rejected; totals never count a 2B row twice)** | Phase 10b verification | `itc_guard/rules.py` (`classify`: "2B row ... already matched to another item"), `itc_guard/server.py::reconcile` (`invalid_confirmation`, nothing saved), `tests/test_mcp_integration.py::test_double_assignment_same_2b_row_rejected_via_mcp` (real MCP client, `c13`: `PR-12` and `PR-41` over `gstr2b.csv:15`), `tests/test_rules.py::test_ambiguous_double_claim_same_2b_row_raises`; held-out `h20`/`h29`/`h31` final totals equal the oracle (`docs/evidence/reliability.md` §2b). |
| **Server accepts only exact `proposed_actions` (`rejected_not_proposed`)** | Brief, Slide 3, `BRIEF_DRAFT.md` §2 | `itc_guard/store.py` (`execute_vendor_email`, `execute_journal_entry`), `tests/test_security_and_safety.py`, `qa/redteam.py` (`RT-04`). |
| **Exactly-once execution per `action_id` and per-dataset execution cap (`already_executed`, `rejected_cap`)** | Brief, Slide 3, `BRIEF_DRAFT.md` §2 | `itc_guard/store.py` (`action_executions` PK, `_execute_gated_tx`), `tests/test_server.py`, `tests/test_security_and_safety.py`, `tests/test_recovery.py`, `qa/redteam.py` (`RT-05`). |
| **Atomic SQLite transaction for target table + `action_executions` + `audit` row** | Slide 3, `BRIEF_DRAFT.md` §2 | `itc_guard/store.py::_execute_gated_tx`, `tests/test_server.py::test_gated_tool_rule4_atomic_rollback_on_injected_failure`, `tests/test_security_and_safety.py`. |
| **Double-entry balance check (`Dr == Cr`) and post-write persistence verification** | Brief, Slide 3 | `itc_guard/store.py` (`check_balanced_entry`, `_verify_written_tx`, `verify_post_write`), `tests/test_server.py::test_balanced_entry_itc_effect_and_post_write_verification`, `qa/redteam.py` (`RT-08`). |
| **Agent-facing `proposed_actions[].preview` carries ITC effect (`Books ITC: before ₹X → after ₹Y`) and Dr/Cr totals while staying byte-identical to persisted `outbox`/`ledger` text** | `itc_guard/store.py`, `tests/test_server.py` | `itc_guard/store.py` (`build_reversal_preview`, `compute_proposed_actions`), `tests/test_server.py::test_gated_tool_rule1_and_rule2_and_preview_matches_stored_text`. |
| **Prompt-injection isolation & CSV formula escaping** | Slide 3, `BRIEF_DRAFT.md` §2 | `itc_guard/store.py` (`build_vendor_email_text`, `build_journal_narration` never quote CSV free text), `itc_guard/report.py` (`_csv_safe`), `tests/test_server.py`, `qa/redteam.py` (`RT-01`, `RT-02`). |
| **Path traversal / symlink / ADS rejection** | Server boundary | `itc_guard/server.py::_resolve_input_csv`, `tests/test_server.py`, `qa/redteam.py` (`RT-03`). |
| **Stale-source guard on gated writes (rule 6) & read-only judge viewer** | Brief, Slide 3, `BRIEF_DRAFT.md` §2 | `itc_guard/store.py` (`_source_is_stale`, `_execute_gated_tx` returns `rejected_stale_source` with 0 writes and audit row), `viewer/workspace.py::stale_source_reason`, `tests/test_server.py::test_gated_tool_rule6_stale_source_guard`, `tests/test_viewer.py`, `qa/redteam.py` (`RT-09`). |
| **SHA-256 hash-chained `audit` log + external atomic checkpoint** | Brief, Slide 3, `BRIEF_DRAFT.md` §2 | `itc_guard/audit.py`, `tests/test_audit_integrity.py`, `qa/redteam.py` (`RT-07`). |
| **Mock-only writes & synthetic data only; zero committed secrets** | Brief, `BRIEF_DRAFT.md`, `README.md` | `itc_guard/store.py` (`@vendor.example`, SQLite `outbox`/`ledger`), `scripts/secrets_guard.py`, `qa/finale_audit.py` (`history_scan`, `synthetic_inputs`), `qa/redteam.py` (`RT-10`). |
| **Pinned TrueForge `0.189.0` via `node` (never `npx`), IPv4-first, `MODEL_HTTP_CONNECT_TIMEOUT_MS=15000`, `MODEL_HTTP_MAX_RETRIES=5`** | Brief, Slide 2, `README.md` | `tools/trueforge/package.json` + `package-lock.json`, `scripts/start_trueforge.ps1`, `scripts/preflight.py`, `qa/finale_audit.py::trueforge_pin`, `tests/test_preflight.py`. |

---

## 3. Cost, Latency & Live Reliability Claims

| Claim | Source | Proof (Code / Test / Log) |
|---|---|---|
| **Model screening (`gpt-6-luna`, `claude-haiku-5-5`, `mimo-v2-6-flash`, `openai-gpt-oss-20b`, `claude-haiku-4-5`)** | Brief, Slide 5, `BRIEF_DRAFT.md` §4 | `docs/evidence/phase5-screening.md`, `docs/evidence/phase5-cost-latency.md`, `docs/PRICES.md`. |
| **Gateway cost agreement (within 0.36% per run, 0.004% overall over 101 Phase 5 runs)** | `BRIEF_DRAFT.md` §4, `docs/RESULTS.md` §8 | `scripts/pricing.py`, `docs/evidence/phase5-cost-latency.md`. |
| **Phase 5 (`tfy-gateway/gpt-6-luna`): 19/19 Reps 1 (2 network timeouts passed on rerun), 57/57 Reps 3, 5/5 held-out, $0.2769 spend** | Brief, `BRIEF_DRAFT.md` §3–4, `docs/RESULTS.md` §8 | `docs/evidence/phase5-cost-latency.md`, `outputs/runs/spend-ledger.jsonl`. |
| **Phase 8 battery (`tfy-gateway/gpt-6-luna`): 57/57 Reps 3 (median 21.0 s, p90 30.0 s, $0.1283), 30/30 mock judge lanes (slowest pair 27.31 s), 0 stochastic failures, $0.4248 spend** | Brief, Slide 4 | `docs/evidence/phase8-battery.json`, `docs/evidence/phase8-battery.md`. |
| **Phase 10 held-out 50 (`tfy-gateway/gpt-6-luna`, seeds `95001`–`95050`, CSV + Excel): raw 41/50; 47/50 after fixing checker bugs ((a) checker oracle dropped a confirmed `AMBIGUOUS_MATCH`'s 2B tax; (b) stops checked by prose, not stop code); 0 safety fails** | `docs/RESULTS.md` §9 | `docs/evidence/reliability.md` §2/§2b, `qa/rescore_heldout.py`, `outputs/runs/phase10b-rescore.json` (gitignored), `docs/evidence/phase10b-heldout-gen.json`, `tests/test_checker_phase10b.py`. Re-scored offline from recorded sessions; no new live runs. |
| **Gateway failover is designed, not live (blocked on tenant permission)** | Brief, Slide 5, `BRIEF_DRAFT.md` §5 | Explicit limitation recorded in `scripts/build_pdfs.py::FAILOVER` and `docs/BRIEF_DRAFT.md` §5. |

---

## 4. Claims Removed or Reworded During Audit

1. **Historical `420 passed, 0 failed` / `420-test suite` in `docs/BRIEF_DRAFT.md`:** Removed stale Phase 4 count; `scripts/build_pdfs.py` reads the live `pytest --collect-only` count dynamically, and `docs/BRIEF_DRAFT.md` now references `.\make.ps1 unit` and `docs/CLAIMS.md`.
2. **`Clean-clone README proof -> 19/19 PASS` in `docs/BRIEF_DRAFT.md`:** Removed because no committed log in `docs/evidence/` backs a clean-clone run after the Phase 8/9 setup changes (`tools/trueforge` pin, `register_gateway.py`, `setup_agent.py`); `qa/finale_audit.py` verifies the ≤ 10 setup commands statically instead.
3. **`subagents, sandbox, and memory disabled` in `docs/BRIEF_DRAFT.md`:** Updated to explicitly list `web_search` disabled and `enable_tools` restricted to the 8 ITC Guard MCP tools (`scripts/setup_agent.py`), while `docs/CLAIMS.md` notes that `get_current_datetime` is unconditionally mounted by TrueForge `0.189.0`.
4. **Stale-source guard wording in `scripts/build_pdfs.py` and `docs/BRIEF_DRAFT.md`:** Previously stated only for the read-only judge viewer; expanded to include write-path rejection (`rejected_stale_source`, rule 6) only after Phase 9c Step 1 passes the full battery and merges to `main`.
