# ITC Guard — Finale Demo Runbook

## 0. Start the services (pinned TrueForge, no `npx`)

TrueForge is pinned to **v0.189.0** in [`tools/trueforge/`](../tools/trueforge/) (`package.json` + committed
`package-lock.json`; `node_modules` is gitignored). Three terminals:

```powershell
.\scripts\start_trueforge.ps1
```

```powershell
.\make.ps1 serve
```

`start_trueforge.ps1` runs `node tools\trueforge\node_modules\@truefoundry\trueforge\dist\cli.js` with
`NODE_OPTIONS=--dns-result-order=ipv4first`, `OUTBOUND_URL_ALLOWED_HOSTS=["localhost","127.0.0.1"]`, and
`MODEL_HTTP_CONNECT_TIMEOUT_MS=15000` / `MODEL_HTTP_MAX_RETRIES=5` (TrueForge's defaults, 5 s and 2 retries, ended
one Phase 8 rehearsal turn on a short network blip; only connect timeouts are retried, so nothing is replayed). If the
install is missing it runs `npm ci --ignore-scripts --prefix tools\trueforge` first (no native build: better-sqlite3 ships prebuilt binaries). There is no `npx` cache involved, so the old
`npm ECOMPROMISED` cache-lock failure cannot happen. The viewer is started by `demo-reset` (below).

## 1. Pre-demo reset and checklist

```powershell
.\make.ps1 demo-reset
.\make.ps1 preflight
```

`demo-reset` backs up `outputs/itc.db` and `outputs/itc.db.audit_checkpoint.json` to
`outputs/backups/<UTC ts>/`, moves anything in `inputs/judge_a`, `inputs/judge_b` or loose `inputs/*.csv|*.xlsx`
into the same backup, creates an empty DB whose audit chain starts with one `demo_reset` row, and restarts the
MCP server (it holds the DB open on Windows; it comes back in the background on `:8765`) and the read-only viewer
("ITC Guard — back office", `http://localhost:8501`).

`preflight` must print **only `PASS`**:

1. Static configuration (`TRUEFORGE_BASE_URL`, `ITC_MCP_URL`, `ITC_MODEL`, `agent/instructions.md`).
2. MCP contract in-process (8 tools, matching annotations).
3. TrueForge reachable at `http://localhost:8790`.
4. **TrueForge version pinned**: `GET /healthz` version equals `tools/trueforge/package.json` (else FAIL).
5. `ITC_MODEL` answers a trivial turn, and **gateway latency OK** (that turn finishes within 20 s).
6. MCP server `itc-guard` reachable at `http://127.0.0.1:8765/mcp` and registered in TrueForge.
7. Agent spec matches [`scripts/setup_agent.py`](../scripts/setup_agent.py) (model, approvals, instructions hash,
   iteration limit 30).
8. Launcher uses `node` + `--dns-result-order=ipv4first` + allow-list + model connect retries, and no `npx`.
9. Demo DB clean: 0 datasets, 0 executions, 0 outbox rows, 0 ledger rows.
10. `inputs/judge_a` and `inputs/judge_b` exist and are empty; no loose input files.
11. Viewer answers on `http://localhost:8501`.
12. Audit chain verifies (hash chain + external checkpoint).
13. Git working tree clean (tagged release).

Offline variant (no LLM call, reports `SKIP`, never `PASS`, for anything it cannot test): `.\make.ps1 preflight --local`.

---

## 2. Live run rules (organiser PDF, "How the live run works")

During the run we may only do what a normal user would: **load the input, type the instruction, and approve or reject
steps.** No code, prompt or settings change after code freeze.

1. Copy the judges' normal input into `inputs/judge_a/` and the hard input into `inputs/judge_b/` (any file names,
   CSV or XLSX).
2. Open TrueForge (`http://localhost:8790`), agent `itc-guard`, and type the **same instruction as for the
   samples** ([`agent/standard_instruction.txt`](../agent/standard_instruction.txt)) with the judges' file names:
   ```text
   Reconcile purchase_register.csv against gstr2b.csv for this month.
   ```
   e.g. `Reconcile judge_a/purchase_register.csv against judge_a/gstr2b.csv for this month.`
3. Answer `ask_user_question` prompts (held `PR-*` items) with the buttons.
4. Click **Approve once** or **Deny** on each `send_vendor_email` / `post_journal_entry` card. No extra chat.
5. Show the viewer: "Emails sent", "Ledger entries", "Exactly-once guard" and the green audit-chain bar.

A result counts if it finishes before questions end (6 min talk + 5 min Q&A). Rehearsed pairs finish in well under
a minute ([`docs/evidence/phase8-battery.md`](evidence/phase8-battery.md)).

**Own-setup failure:** if our laptop setup fails, we may show a backup recording, but criterion 1 (live run) is then
capped at 7/20. A venue network or power failure gets a new slot instead. So run `demo-reset` + `preflight` before the
slot, and keep TrueForge, the MCP server and the viewer running.

---

## 3. Interruption & turn-error recovery

**On any mid-turn error, network timeout, HTTP 429, browser disconnect, or accidental cancel, re-send the same
instruction** (same session or a new one). Re-typing the instruction is a normal user action.
The error seen in Phase 8 rehearsals was `[Model Error] Cannot connect to API: other side closed` (the gateway
connection dropped mid-request; TrueForge retries only connect timeouts). If `http://localhost:8790/healthz`
stops answering, restart TrueForge (§0) and re-send.

1. **Idempotent load & saved confirmations:** `load_month` hashes both `(filenames, bytes)` into `dataset_id`.
   Confirmations already given stay in `dataset_confirmations` and are restored automatically.
2. **No duplicate emails or ledger rows:** every executed gated action is stored atomically in
   `action_executions(action_id PK)` with its `outbox` / `ledger` row and `audit` row, anchored by
   `itc.db.audit_checkpoint.json`.
3. **No duplicate approval cards:** `reconcile` and `list_actions` mark completed actions
   `"execution_status": "already_executed"`; the agent skips them.
4. **Server guard:** a repeated gated call returns `{"status": "already_executed"}` and writes nothing. The viewer's
   "Exactly-once guard" panel counts these refusals ("repeats blocked ×N").

---

## 4. Fault recovery playbook (verified live in Phase 7 Part 6)

| Fault | Presenter action | Expected outcome |
|---|---|---|
| **(a) MCP server killed mid-turn** | `.\make.ps1 serve`, then re-send the instruction. | Resumes; 0 duplicate writes. |
| **(b) TrueForge killed mid-turn** | `.\scripts\start_trueforge.ps1` (pinned, `node`, no `npx`), new session, re-send the instruction. | Resumes from SQLite; `already_executed` reported; 0 duplicates. |
| **(c) Judge denies every card** | Click **Deny** on each card. | Turn finishes, report exported, denied actions listed; 0 outbox/ledger rows. |
| **(d) Instruction re-sent after approvals** | Re-send the instruction. | 0 new approval cards, 0 duplicate rows. |
| **(e) Gateway or tool stall (40 s+)** | Wait up to ~60 s; if the turn aborts, wait 5 s and re-send. | Completes or recovers; 0 duplicates. |
