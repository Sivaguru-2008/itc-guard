# ITC Guard — Finale Demo Runbook

Two parts. **Part A** is done before the slot and is never shown. **Part B** is the six-minute demo: three
ordinary user steps per case. Part C states the organiser's live-run rules; Part D is the recovery playbook,
kept for reliability but not a planned demo step.

---

## A. Pre-presentation checklist (before the slot)

One command, from the project folder:

```powershell
.\make.ps1 demo-start
```

It must end with `READY`. What it does, in order:

1. **TrueForge** (pinned **v0.189.0** in [`tools/trueforge/`](../tools/trueforge/), `package.json` + committed
   `package-lock.json`): started in the background with `node` (never `npx`) by
   [`scripts/start_trueforge.ps1`](../scripts/start_trueforge.ps1)` -Background` with
   `NODE_OPTIONS=--dns-result-order=ipv4first`, `OUTBOUND_URL_ALLOWED_HOSTS=["localhost","127.0.0.1"]` and
   `MODEL_HTTP_CONNECT_TIMEOUT_MS=15000` / `MODEL_HTTP_MAX_RETRIES=5`. If this checkout's TrueForge already runs
   on `:8790`, it is left as is. Log: `outputs\trueforge.log`.
2. **Reset** (`demo-reset`): stops our MCP server and viewer (they hold `outputs\itc.db` open on Windows), backs
   up `outputs\itc.db`, its audit checkpoint and any judge inputs to `outputs\backups\<UTC ts>\` (byte-checked,
   nothing deleted), and starts an empty DB whose audit chain begins with one `demo_reset` row.
3. **MCP server** `itc-guard` on `http://127.0.0.1:8765/mcp` and the **judge view** on `http://127.0.0.1:8501`
   (loopback only), each in the background.
4. **Preflight** ([`scripts/preflight.py`](../scripts/preflight.py)) must print only `PASS`:
   1. Static configuration (`TRUEFORGE_BASE_URL`, `ITC_MCP_URL`, `ITC_MODEL`, `agent/instructions.md`).
   2. MCP contract in-process (11 tools, matching annotations).
   3. TrueForge reachable at `http://localhost:8790`.
   4. **TrueForge version pinned**: `GET /healthz` version equals `tools/trueforge/package.json`.
   5. `ITC_MODEL` answers a trivial turn through TrueForge, within 20 s (**gateway latency OK**).
   6. MCP server `itc-guard` reachable and registered in TrueForge.
   7. Agent spec matches [`scripts/setup_agent.py`](../scripts/setup_agent.py) (model, approvals, instructions
      hash, iteration limit 30).
   8. Launcher uses `node` + `--dns-result-order=ipv4first` + allow-list + model connect retries, no `npx`.
   9. Demo DB clean: 0 datasets, 0 executions, 0 outbox rows, 0 ledger rows.
   10. `inputs/judge_a` and `inputs/judge_b` exist and are empty; no loose input files.
   11. Viewer answers on `http://localhost:8501`.
   12. Audit chain verifies (hash chain + external checkpoint).
   13. Git working tree clean (tagged release).
5. Opens three browser tabs: the judge view, and the `itc-guard` agent page twice
   (`http://localhost:8790/agents/itc-guard`, one per case).

> **Use the agent's page, never TrueForge's sidebar "New Chat".** "New Chat" (`/?try_agent_name=itc-guard`)
> opens a plain chat on TrueForge's default model with **no MCP tools and no approval gates**; in a Phase 9
> rehearsal it answered `[Model Error] Cannot connect to API`. The agent page's message box shows an
> **`itc-guard`** chip, and its sessions carry the agent's model, tools and approvals.

Safety of the command itself:

- **Idempotent.** Run it again and it ends in the same state: services that run are reused, the reset backs up
  first. Exit code 0 only when preflight passes; otherwise it prints `NOT READY` and the failing check.
- **Never stops an unrelated program.** Our services are recognised by command line (this checkout's pinned
  TrueForge, `python -m itc_guard.server`, `streamlit run viewer\app.py`). If anything else holds `:8790`,
  `:8765` or `:8501`, it stops with `NOT READY: port … is held by an unrelated program … It was NOT stopped`.
- It changes no code, prompt or agent setting; preflight only **checks** the agent spec.

Then, still before the slot:

- [ ] Arrange the three tabs: judge view (left), TrueForge chat 1 = normal case, chat 2 = hard case. Both
      chats show the `itc-guard` chip above the message box.
- [ ] Laptop on mains power, sleep off, projector at 1280×720 or larger.
- [ ] Have the judges' two pairs of files reachable (USB stick or Downloads).

Offline variant (no LLM call; reports `SKIP`, never `PASS`, for what it cannot test): `.\make.ps1 preflight --local`.

Single steps, when `demo-start` is not wanted. Use the wrapper. Its exit code is the script's own, and the
scripts' log lines on stderr (`HTTP Request: …`) are printed as plain text, never treated as an error, even
when the output is piped or captured. The fallback line runs the same script directly from the project folder,
if the wrapper itself cannot be used:

| Step | Wrapper | Fallback (direct) |
|------|---------|-------------------|
| Reset demo state | `.\make.ps1 demo-reset` | stop our viewer and MCP server, then `.\.venv\Scripts\python.exe scripts\demo_reset.py`, then `.\make.ps1 serve` and `.\make.ps1 viewer` |
| Preflight (expect 15 × `PASS`) | `.\make.ps1 preflight` | `.\.venv\Scripts\python.exe scripts\preflight.py` |
| Finale audit | `.\make.ps1 audit` | `.\.venv\Scripts\python.exe -m qa.finale_audit` |
| Red-team scenarios | `.\make.ps1 redteam` | `.\.venv\Scripts\python.exe -m qa.redteam` |

---

## B. The six-minute demo: three steps

The agent, the instruction, the settings and the code are the same as for the samples. The presenter only
loads files, types the instruction, and answers TrueForge's own cards.

| Time | Step | What the presenter does | What the judges see |
|---|---|---|---|
| 0:00–0:45 | Context | One sentence on the problem; point at the judge view and the two empty chats. | Green **Audit intact** badge (1 entry) |
| 0:45–1:45 | **1. Load** | In the judge view, tab **Normal case**: pick the judges' Purchase Register and GSTR-2B (CSV or XLSX, any file names), click **Save both files**. Same in tab **Hard case**. | Each file's name, size and sha256 |
| 1:45–2:30 | **2. Run** | In each tab, copy the instruction shown under step 2 and paste it into that case's own TrueForge `itc-guard` chat (the button "Open a new TrueForge itc-guard chat" opens the agent page), press Enter. | TrueForge turns and MCP tool calls stream in both chats |
| 2:30–5:00 | **3. Approve, reject, answer** | In each chat, click **Approve once** or **Deny** on every `send_vendor_email` / `post_journal_entry` card, and answer any `ask_user_question` (held `PR-*` items) with its buttons. | Native approval and question cards in TrueForge |
| 5:00–6:00 | Inspect | TrueForge chat + Judge view: point at **Chase these suppliers first** (top 5 + why + next step), **Audit check** (green/red), totals, `file:row` evidence, action statuses, time and cost. | Ranked suppliers, **Audit intact** badge, exact ₹ totals, EXECUTED / DENIED / PENDING, exactly-once count, session cost |

The instruction is the standard one ([`agent/standard_instruction.txt`](../agent/standard_instruction.txt)),
with only the two file names filled in, exactly as for the samples:

```text
Reconcile purchase_register.csv against gstr2b.csv for this month.
```

e.g. `Reconcile judge_a/Purchases Sept.csv against judge_a/Supplier statement.csv for this month.` The judge
view writes this line for you; you can also type it.

Presenter: if a judge brings a GSTR-2B Excel downloaded from the GST portal, delete the title rows above the
column headers first (the header must be row 1); otherwise the agent stops with a 'missing column' message
and makes no changes.

**The two cases run in separate TrueForge sessions** and separate input folders (`inputs/judge_a`,
`inputs/judge_b`), so they may run at the same time. Concurrent normal + hard sessions were verified in three
mock judge days in Phase 8 (30/30 lanes; [`docs/evidence/phase8-battery.md`](evidence/phase8-battery.md)) and
again in Phase 9 (29/30; the one failure was an extra question before loading, figures correct;
[`docs/evidence/phase9-demo-start.md`](evidence/phase9-demo-start.md)): every dataset id
and action id is content-addressed, so approvals and writes cannot cross between cases. If time is short,
run the normal case first.

What step 3 shows in the judge view (refreshes every 3 s):

- **Audit badge (top right):** green **Audit intact** with entry count and 12-char `head_hash`, or red
  **Audit broken** stating where verification failed.
- **Result badge:** waiting / agent still working / *exported report.json matches these figures exactly* /
  **safe stop** (e.g. missing column, file over 2 MB, the same file twice) with the engine's message.
- **Totals:** ITC per books, per 2B, supported by 2B, at risk, held for confirmation, each with the item ids it
  adds up.
- **Suppliers to chase:** ranked highest ITC at risk first, with `Why`, `Next step`, action status, and `file:row` refs.
- **Discrepancies:** counts per category and one row per invoice with `books ref`, `2B ref`, candidates,
  amounts, action and reason; *Source evidence* opens any invoice's verbatim file rows.
- **Actions:** every proposed vendor email and reversal entry, with **EXECUTED** (approved in TrueForge),
  **DENIED in TrueForge**, **PENDING** (card waiting, or not requested yet), and repeats blocked by the
  server's exactly-once guard. Approval outcomes are read from TrueForge's session events; the page never
  approves anything.
- **Measured time and cost:** each TrueForge session for that case with turn status, duration and
  `total_cost_in_usd`, plus the audit-log time from `load_month` to `export_report`.

A result counts if it finishes before questions end (6 min talk + 5 min Q&A). Rehearsed pairs finish in under
30 s of agent time, not counting the time a person takes to click.

---

## C. Live-run rules (organiser PDF, "How the live run works")

During the run we may only do what a normal user would:
**load the input, type the instruction, and approve or reject steps.** No code, prompt or settings change after code freeze (16 Dec 2026, 11:00 IST). Picking files in
the judge view is loading the input; copying the shown instruction is typing the instruction.

**Own-setup failure:** if our laptop setup fails, we may show a backup recording, but criterion 1 (live run) is
then capped at 7/20. A venue network or power failure gets a new slot instead. So run
`.\make.ps1 demo-start` before the slot and keep its three services running.

---

## D. If something goes wrong (reliability playbook, not a demo step)

**On any mid-turn error, network timeout, HTTP 429, browser disconnect, or accidental cancel, re-send the same
instruction** (same session or a new one). Re-typing the instruction is a normal user action. The errors seen in
rehearsals were `[Model Error] Cannot connect to API: other side closed` and `... getaddrinfo ENOTFOUND
gateway.truefoundry.ai` (a Wi-Fi/DNS blip). TrueForge 0.189.0 retries only connect timeouts, so
`scripts/start_trueforge.ps1` preloads `scripts/trueforge_resilience.cjs`: DNS failures are retried for ~15 s and
then answered from the last good address, and model requests the gateway dropped (socket closed, reset, 502/504/52x)
are re-sent up to 4 times. Model requests have no side effects, so this never repeats a tool action; the MCP server
is never retried. Each retry is logged as `[itc-resilience]` in `outputs\trueforge.log.err`. Preflight's
**TrueForge network retries loaded** check fails if the running TrueForge was started without it: stop it and run
`.\make.ps1 demo-start -NoReset`. A network outage longer than these retries still ends the turn: reconnect
(phone hotspot as backup), then re-send.

If a service died, restart only what is missing **without touching the run's state**:

```powershell
.\make.ps1 demo-start -NoReset
```

(`-NoReset` keeps the DB and the judge inputs; preflight then reports the two empty-state checks as `SKIP`.)

1. **Idempotent load & saved confirmations:** `load_month` hashes both `(filenames, bytes)` into `dataset_id`.
   Confirmations already given stay in `dataset_confirmations` and are restored automatically.
2. **No duplicate emails or ledger rows:** every executed gated action is stored atomically in
   `action_executions(action_id PK)` with its `outbox` / `ledger` row and `audit` row, anchored by
   `itc.db.audit_checkpoint.json`.
3. **No duplicate approval cards:** `reconcile` and `list_actions` mark completed actions
   `"execution_status": "already_executed"`; the agent skips them.
4. **Server guard:** a repeated gated call returns `{"status": "already_executed"}` and writes nothing; the
   judge view counts these as "repeats blocked".

| Fault | Presenter action | Expected outcome |
|---|---|---|
| **(a) MCP server killed mid-turn** | `.\make.ps1 demo-start -NoReset`, then re-send the instruction. | Resumes; 0 duplicate writes. |
| **(b) TrueForge killed mid-turn** | `.\make.ps1 demo-start -NoReset`, new chat, re-send the instruction. | Resumes from SQLite; `already_executed` reported; 0 duplicates. |
| **(c) Judge denies every card** | Click **Deny** on each card. | Turn finishes, report exported, denied actions listed; 0 outbox/ledger rows. |
| **(d) Instruction re-sent after approvals** | Re-send the instruction. | 0 new approval cards, 0 duplicate rows. |
| **(e) Gateway or tool stall (40 s+)** | Wait up to ~60 s; if the turn aborts, wait 5 s and re-send. | Completes or recovers; 0 duplicates. |
| **(f) Agent asks which files to use** before loading (2 of 57 Phase 9 live runs, `QA-18`) | Answer in its question box with the two file names from the instruction line, e.g. `judge_a/purchase_register.csv and judge_a/gstr2b.csv`. | Agent loads those files and continues; same figures. |
| **(g) `Cannot connect to API: getaddrinfo ENOTFOUND` / `other side closed`** after the retries above | Check Wi-Fi (switch to the hotspot if needed), then re-send the instruction in the same chat. | Resumes; saved confirmations restored; 0 duplicates. |

Faults (a)–(e) were verified live in Phase 7 Part 6 (`qa/part6_faults.py`, [`docs/reports/RECOVERY_TEST_REPORT.md`](reports/RECOVERY_TEST_REPORT.md)); (f) in the
Phase 9 battery ([`docs/evidence/phase9-demo-start.md`](evidence/phase9-demo-start.md)).

---

## E. Before and after (Phase 9)

| | Before | After |
|---|---|---|
| Setup | 3 terminals: `start_trueforge.ps1`, `make.ps1 serve`, `demo-reset`, then `preflight` | `.\make.ps1 demo-start` (one command, opens the tabs) |
| Load | Copy files into `inputs\judge_a` / `inputs\judge_b` in Explorer | Pick two files per case in the judge view |
| Run | Type the instruction with the paths worked out by hand | Copy the instruction the judge view fills in |
| Approve | TrueForge cards | TrueForge cards (unchanged) |
| Inspect | Back-office view: emails, ledger, exactly-once guard | Judge view per case: totals, categories, `file:row` evidence, action statuses incl. denied and pending, time and cost |
