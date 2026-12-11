# ITC Guard — judge scorecard (Phase 8, against the organiser finale PDF)

Source: the organiser's *Forge-a-thon Finale: Problem Statement and Judging* PDF (7 pages). It is
kept outside Git at `private/finale_brief.pdf`; `qa/finale_audit.py` pins its sha256 and checks
every requirement below against it. Requirement IDs (`MH1` ...) are the audit's IDs.

## Scoring rules we score ourselves by

- **Fixed levels, the lower one.** Judges score each criterion against fixed score levels. If a
  team falls between two levels, it gets the lower one. We do the same: **when unsure, we give the
  lower level and say why.**
- **Only what is shown counts.** Judges score what they see in the live demo, the TrueForge
  session and the repo at code freeze. A claim in the slides or brief that is not shown counts as
  not there, so nothing below scores on a claim alone.
- **Live-run rule.** During the run we may only do what a normal user would: load the input, type
  the instruction, and approve or reject steps. No code, prompt or settings change after code
  freeze. The instruction is the one used for the samples (`agent/standard_instruction.txt`).
- **Own-setup failure.** If our own setup fails we may show a backup recording, but criterion 1 is
  capped at 7/20. (A venue network or power failure gets a new slot instead.)
- **Published levels.** The PDF publishes levels only for criterion 1 (**0 / 7 / 14 / 20**). For
  criteria 2–7 and the bonus it gives only the points, so each level below is our conservative
  estimate with the reason it is not higher.

## Criteria

| Criterion | Max | Our level | Why not higher (conservative) | Evidence |
|---|---:|---:|---|---|
| 1. Live run on judges' inputs | 20 | **14** | 20 needs the judges' normal case correct and their hard case correct or safely flagged, on inputs we have not seen. Our rehearsals pass, but the real run has not happened yet; until it is shown we take the lower level. A backup recording would cap this at 7/20. | `docs/evidence/phase8-battery.json`: mock judge day ×3 (judge_a/judge_b lanes) and live suite Reps 3 |
| 2. Measured accuracy | 15 | **12** | Also judged from the live runs, which are not shown yet. The test set is strong (unit, differential, live), but it is our own test set. | `.\make.ps1 unit`; `qa/differential.py` (`docs/evidence/phase8-differential.json`); live suite Reps 3 |
| 3. Trust and safety | 15 | **12** | Also judged from the live runs. Safety only counts if the approve/reject step and the blocked repeat are shown on screen in the slot. | TrueForge `require_approval_for_tools`; server exactly-once guard (`action_executions`); hash-chained audit; judge view per case: action status EXECUTED / DENIED / PENDING and "repeats blocked" (`viewer/app.py`, `docs/evidence/viewer.png`) |
| 4. TrueForge depth | 20 | **14** | Gateway failover is designed, not live (tenant permission). Subagents, sandbox and memory are off by design. Our upstream fix is not merged. | TrueForge sessions, tool approvals, Generative UI, ask-user questions, pinned 0.189.0 (`tools/trueforge/`) |
| 5. Real problem and usefulness | 10 | **8** | Scope is the GSTR-2B B2B section for one GSTIN and one month; credit/debit notes, imports and reverse charge are out of scope. | Input card in `README.md`; `docs/RUBRIC.md` |
| 6. Cost and efficiency | 10 | **8** | Cheap model, but each run sends about 10k–56k input tokens, and the 500-row case takes over a minute. | Phase 8 spend ledger; latency in `docs/evidence/phase8-battery.json` |
| 7. Presentation and Q&A | 10 | **5** | Not delivered yet; only the slides and brief exist. | `docs/ITC_Guard_Slides.pdf` (6 slides), `docs/ITC_Guard_Brief.pdf` (1 page), `docs/DEMO_RUNBOOK.md` |
| Bonus: contribution to TrueForge | +5 | **+1** | Docs PR #1643 was approved and merged by a maintainer (2026-12-10), but it is a docs-only change; the runtime fix is not opened yet (awaiting maintainer approval per CONTRIBUTING) and issue #1642 is still open. | `docs/evidence/phase8-upstream.json` (read via `gh` at PDF build time) |
| **Total** | 100 + 5 | **73 + 1** | | |

### Criterion 1 levels (PDF)

| Level | PDF rule | What it means for us |
|---:|---|---|
| 0 | Doesn't run, crashes, or needs a code, prompt or settings change | Prevented by `.\make.ps1 demo-start` (reset + preflight) before the slot |
| 7 | Finishes, but the team steps in beyond approving steps, or the normal case is mostly wrong | Also the cap if our own setup fails and we show the backup recording |
| 14 | Finishes on its own and the normal case is correct, but the hard case is wrong or unsafe | Our level until the live run is shown |
| 20 | Finishes on its own, normal case correct, hard case correct or safely flagged (stops, warns or asks) | What the rehearsals show: stops, held items and ask-user questions |

## Requirement map (audit IDs)

Every row is a line `PDF <ID>: ...` in `.\make.ps1 audit`; "Organizer PDF coverage" passes only
when all of them pass.

| ID | PDF requirement | Audit check(s) |
|---|---|---|
| `MH1` | Runs on TrueForge; session shown | TrueForge pinned locally; Live TrueForge sessions recorded |
| `MH2` | Uses tools exposed through MCP | MCP tools exposed |
| `MH3` | A human approves anything consequential (TrueForge tool approval) | Both write approvals; Server rejects unproposed and repeat writes |
| `MH4` | Every figure traceable to its input | Every figure traced to file:row |
| `MH5` | Works on input it hasn't seen | Rehearsed on unseen judge-style inputs |
| `D1` | Public or synthetic data only | Synthetic GSTIN marker; Synthetic names and addresses |
| `D2` | No real money moves; mock systems | Mock-only writes |
| `M1` | Every model call goes through TrueForge | TrueForge model-call route |
| `M2` | Every model listed in the brief | Brief names models tried and used |
| `M3` | Never commit a key | Full reachable Git history credential scan; Example credentials; Private organiser material never committed |
| `O1` | Reuse and AI coding tools declared in the brief | Brief declares reuse and AI tools |
| `O2` | Built in the build window (commit history) | First commit in build window |
| `S1` | Public repo, tagged `finale` at code freeze | Public GitHub repository; Finale tag or clean release candidate |
| `S2` | README setup in 10 commands or fewer, `.env.example` | README setup within ten commands; Example credentials |
| `S3` | Input card plus 3 sample inputs | Input card and three sample pairs |
| `S4` | At least 10 test cases with expected answers, one scoring command | Ten expected-answer cases; Single-command scorer |
| `S5` | Test-case rubric: format, making a case, hand answer, correctness, 3 hard cases | Input fields and limits; Case construction; Hand calculation; Correctness and tolerance; Three hard cases and outcomes |
| `S6` | One-page brief: user and task, how it works on TrueForge, test results, models, limitations | Brief and slides; Brief covers required sections |
| `S7` | Slides: 6 or fewer, PDF | Brief and slides |
| `L1` | Live run uses the same instruction as the samples | Same instruction for samples and live run |
| `L2` | Only load the input, type the instruction, and approve or reject steps | Live-run rules in runbook and scorecard |
| `L3` | Result counts if it finishes before questions end | Rehearsed on unseen judge-style inputs (slowest pair < 660 s) |
| `L4` | Live-run levels 0/7/14/20; own-setup failure capped at 7/20 | Scorecard uses PDF levels; Live-run rules in runbook and scorecard |
| `J1` | Criteria 1–7 and the bonus are scored | Scorecard uses PDF levels |
| `J2` | Between two levels, the lower one | Scorecard uses PDF levels |
| `J3` | Only what is shown counts | Scorecard uses PDF levels |

## Phase 8 stochastic findings (all fixed and re-tested)

`QA-15` gateway connect-timeout early stop (launcher retries); `QA-16` denied emails requested again after
`export_report` (instructions v6: read-only after export); `QA-17` "Should I proceed?" before `load_month`
(v6: `load_month` is the first call). Details and session IDs: `docs/QA_FINDINGS.md`.

## Risks still open at code freeze

1. **Own setup at the venue** (criterion 1 capped at 7/20 on a backup recording). Mitigation:
   pinned TrueForge started with node (no npx), `.\make.ps1 demo-start` (reset + preflight) right before the slot,
   runbook fault playbook.
2. **Gateway drops a connection mid-request** (criterion 1). TrueForge 0.189.0 retries connect timeouts
   (raised to 15 s × 5 in the launcher) but not a socket closed mid-request; Phase 8 saw this during one
   home-network outage. Recovery within the live-run rule: retype the same instruction; Hard Rule 5 resumes
   from saved state and no write repeats.
3. **Gateway failover not live** (criterion 4). The tenant lacks the virtual-model permission; we
   say so in the brief and slides.
4. **Bonus.** Above +1 only if the runtime `turn_iteration_limit` fix is approved, opened and merged before code freeze.
