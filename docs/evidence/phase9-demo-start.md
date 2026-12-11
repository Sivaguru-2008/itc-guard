# Phase 9: one-command start and judge view (2026-12-10)

Model `tfy-gateway/gpt-6-luna`, pinned TrueForge 0.189.0, instructions unchanged (preflight `instr_sha=16186e1ebec5`).
No change to the engine, the MCP server, the agent spec or `agent/instructions.md`.

## `.\make.ps1 demo-start` (measured on this laptop)

| Test | Result |
|---|---|
| Cold: TrueForge not running (the Phase 8 instance had died on its own) | started TrueForge, reset, MCP + viewer up; preflight 13/14 PASS, only `Git clean` FAIL (uncommitted work); 56 s |
| Run again (idempotency) | `trueforge: already running (pid 38212), left as is`; same end state; 33 s |
| Unrelated program holding `:8501` (`python -m http.server 8501`), `-NoReset` path | `NOT READY: port 8501 (viewer) is held by an unrelated program ... It was NOT stopped`; exit 1; program still alive |
| Same, default (reset) path | same refusal **before** the reset: backups 6 → 6, DB untouched |
| `-NoReset` after the port was freed | viewer started; `Demo DB clean` and `inputs/ empty` reported `SKIP` (never `PASS`) |
| Output piped (`2>&1`) under Windows PowerShell 5.1 | first attempt aborted on preflight's stderr log lines; fixed (native stderr no longer terminating) and re-run OK |

## Judge view, driven in a browser against live TrueForge

- Normal case: `pair1_normal` CSV pair, Hard case: `pair1_hard` XLSX pair, picked in the two workspaces and saved:
  files in `inputs/judge_a` and `inputs/judge_b` byte-identical to the sources (`cmp`).
- The view filled in the standard instruction: `Reconcile judge_a/purchase_register.csv against judge_a/gstr2b.csv for this month.`
- Both sessions ran **at the same time** from the agent page (`/agents/itc-guard`), each in its own TrueForge session.
- Normal case: native `send_vendor_email` approval card in TrueForge; the view showed the action as
  `PENDING: approval card waiting in TrueForge`, totals books ₹96.00 / 2B ₹91.00 / supported ₹91.00 / at risk ₹5.00,
  `Agent still working: report not exported yet`, and the session's measured cost.
- Hard case: XLSX loaded; ₹18.00 held for confirmation while the agent asked its question.
- The approve / deny / answer clicks were **not** made by the assistant (blocked as a human-only step);
  they are the presenter's ordinary actions.

### Defects found by this rehearsal and fixed

1. **TrueForge's sidebar "New Chat" is not the agent.** `/?try_agent_name=itc-guard` opened an inline session on the
   default model (`gemini/gemini-3-1-flash-lite`, no MCP tools, no approvals) that failed with
   `[Model Error] Cannot connect to API: connect ECONNREFUSED 127.0.0.1:8794`. All links now open
   `/agents/itc-guard` (agent chip shown above the message box); the runbook says so.
2. **Stale `report.json` read as "finished".** `outputs/<dataset_id>/` survives `demo-reset` and dataset ids are
   content-addressed, so a rehearsal's export looked like the agent had finished. "Finished" now requires an
   `export_report` audit row since the reset (regression test added).
3. **`sessions.list(limit=50)` returns HTTP 400** in TrueForge 0.189.0; the view uses 25 per page.

## Live batteries

Attempt 1 of the full live suite (3 reps) was **aborted at run 25/57**: runs 1–11 PASS, then from run 12 every
turn ended with `[Model Error] Cannot connect to API: getaddrinfo ENOTFOUND gateway.truefoundry.ai` (laptop DNS
outage, 0 tokens, $0.00 per failed run; e.g. session `01m9gdzvt0qaetjg1m86532855`). The runner booked these as
`FAIL`, not `INFRA STOP`, because TrueForge itself stayed up. Re-running `c10_inject` alone once DNS was back:
PASS ($0.0018, 17 s). The battery was then restarted from run 1 (attempt 2, below). This is the venue-network
risk in `docs/JUDGE_SCORECARD.md` (risk 2): if it happens in the slot, re-send the same instruction.

Attempt 2 stopped at run 8/57 (runs 1–8 PASS) because the laptop shut down (Windows event 6006 at 22:31:09).
After the reboot, `.\make.ps1 demo-start -NoBrowser` brought TrueForge, MCP and the viewer back from cold in
70 s with preflight 13/14 PASS (only `Git clean` FAIL, uncommitted work).

Attempt 3, complete (2026-12-11):

| Battery | Result | Time | Spend (ledger `phase9`) |
|---|---|---|---|
| Full live suite, 3 reps (`outputs/runs/summary-20261211T055459Z.json`) | **57/57 PASS** on every expected-answer check; 2 runs tagged `UNEXPECTED_QUESTION` (below), so the runner exits 1 | median 19.8 s, p90 31.9 s, max 81.5 s (`c03_clean_400`) | $0.1345 |
| Mock judge days x3, normal + hard at the same time (`outputs/runs/phase9-judge-day{1,2,3}.json`) | **29/30 lanes PASS**; day 3 pair 1 hard lane FAIL on `UNEXPECTED_QUESTION` only (figures correct: ₹96.00 / ₹96.00 / ₹96.00 / ₹0.00) | median pair 16.7 s, slowest pair 29.1 s | $0.0493 |
| Fault recovery (a)–(e), `qa/part6_faults.py` (kills and restarts MCP and TrueForge) | **5/5 PASS**, 0 duplicate writes; audit chain verified, 459 rows | 23.7–64.7 s per fault | $0.0159 |

### Defect found by the batteries and fixed: fault suite restarted TrueForge through npx

After the fault suite, `demo-start` printed `NOT READY: port 8790 (TrueForge) is held by an unrelated program ...
npm-cache\_npx\...\cli.js ... It was NOT stopped` and exited 1. `qa/part6_faults.py` restarted TrueForge (fault b)
from a hard-coded Phase 7 `npx` cache path (same 0.189.0, but without the launcher's model connect-retry settings).
`demo-start` refused it correctly. The fault suite now restarts the pinned `tools/trueforge` CLI with the same
environment as `scripts/start_trueforge.ps1`. Re-run: faults (a)–(e) **5/5 PASS** ($0.0182; audit chain 43 rows
verified), then `demo-start` reported `trueforge: already running (pid 37176), left as is` and preflight 13/14 PASS
(only `Git clean`, the two uncommitted files of this fix).

### `UNEXPECTED_QUESTION` (QA-18, open)

In 3 of 87 live runs the agent asked a question before its first tool call even though the instruction names both
files: `"What are the two file names to load?"` (`c11_formats` rep 1, `01m9hv037b25ddpptks0yn03p6`),
`"Which files should I use? ..."` (`c14_negative_amounts` rep 1, `01m9hv46g7603r6qktcx17ebbe`) and
`"Would you like me to begin the reconciliation?"` (judge day 3 pair 1 hard, `01m9hwktcbfdkzvt9f5ax0vsgh`).
Each run, once answered, finished with the expected figures and approvals; no figure was wrong and nothing was
written without approval. The same behaviour was seen in Phase 7/8 (QA-14, QA-17) and was zero in the Phase 8
battery. The agent instructions were **not** changed in Phase 9. In the slot the presenter answers the question
with the two file names (runbook D, fault (f)); this is an ordinary user action but costs about 10 s.
