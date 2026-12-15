# ITC Guard

A TrueForge agent that reconciles one GSTIN's **GSTR-2B (B2B)** against its **purchase register**
for one month, reports input tax credit that is **supported by 2B** (`itc_supported_by_2b`), **at
risk**, or **needs review** — every figure traced to `file:row` — and, only after human approval,
emails vendors (mock outbox) and posts duplicate-reversal entries (mock ledger).

> Reconciliation assessment against GSTR-2B, not a determination of legal ITC eligibility (s.16/17
> conditions not checked).

All data in this repository is synthetic. Full specification: [AGENTS.md](AGENTS.md). Platform API
notes: [docs/PLATFORM_NOTES.md](docs/PLATFORM_NOTES.md).

---

## Quick setup (≤ 10 commands)

Install Python 3.11+ and Node.js 22.14+ with npm. TrueForge is pinned to **v0.189.0** in `tools/trueforge/` (`package.json` + `package-lock.json`); it runs with `node` directly, never `npx`. From the project directory in each terminal, use these ten commands. After copying the environment file, fill in your gateway credentials and set ITC_MODEL to tfy-gateway/gpt-6-luna. The two server commands stay running in separate terminals.

**Windows (PowerShell)**

```powershell
git clone https://github.com/Sivaguru-2008/itc-guard.git itc-guard
cd itc-guard
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env: set TFY_API_KEY and ITC_MODEL=tfy-gateway/gpt-6-luna
npm ci --ignore-scripts --prefix tools/trueforge
.\scripts\start_trueforge.ps1
.\make.ps1 serve
.\.venv\Scripts\python scripts/register_gateway.py
.\.venv\Scripts\python scripts/setup_agent.py
```

**macOS / Linux**

```bash
git clone https://github.com/Sivaguru-2008/itc-guard.git itc-guard
cd itc-guard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
# Edit .env: set TFY_API_KEY and ITC_MODEL=tfy-gateway/gpt-6-luna
npm ci --ignore-scripts --prefix tools/trueforge
OUTBOUND_URL_ALLOWED_HOSTS='["localhost","127.0.0.1"]' NODE_OPTIONS=--dns-result-order=ipv4first MODEL_HTTP_CONNECT_TIMEOUT_MS=15000 MODEL_HTTP_MAX_RETRIES=5 node tools/trueforge/node_modules/@truefoundry/trueforge/dist/cli.js
.venv/bin/python -m itc_guard.server
.venv/bin/python scripts/register_gateway.py
.venv/bin/python scripts/setup_agent.py
```

---

## Input card

Supply two distinct files in books, then 2B order. CSV and XLSX may be mixed and filenames may vary. Excel workbooks use the first worksheet, including native dates and numbers. A valid header alone means zero invoices. Day-first dates include `7/9/2026`. Western and Indian digit grouping are accepted, and a blank or hyphen in a tax head means zero. Keep invoice numbers as text in Excel. Scientific-notation invoice text needs review because the original digits may be lost. Otherwise eligible numeric invoice numbers differing only in leading zeros require confirmation. The final screen lists every flagged invoice with its amount at risk, references and action.

- **Files:** two separate files for one buyer GSTIN and one month: the purchase register (books)
  first, then the GSTR-2B B2B section. Each may be `.csv` or `.xlsx` (first worksheet), with any
  name; `purchase_register.csv` and `gstr2b.csv` are only examples. The same file given twice stops.
- **Columns:** either canonical names (`gstin, supplier_name, invoice_no, invoice_date,
  taxable_value, igst, cgst, sgst`, optional `cess`) or GST portal headers (`GSTIN of supplier`,
  `Trade/Legal name`, `Invoice number`, `Invoice Date`, `Taxable Value (₹)`, `Integrated Tax(₹)`,
  `Central Tax(₹)`, `State/UT Tax(₹)`, optional `Cess(₹)`), matched case-, space-, and
  `₹`/`Rs`-insensitively.
- **Header row:** title rows above the column headers are skipped, including the GST portal's
  GSTR-2B Excel layout with its two-row header. The header must be within the first 10 non-blank
  rows; otherwise the agent stops with a 'missing column' message and makes no changes. Row
  references stay the row numbers Excel shows.
- **Limits:** at most **500 data rows** and **2 MB** per file. Encoding: UTF-8 (BOM ok) with
  Windows-1252 (`cp1252`) fallback.
- **Dates:** year-first (`2026-09-07`) or day-first (`07-09-2026`, `7/9/2026`, `07.09.2026`),
  never month-first; four-digit year required. Excel date cells are accepted. Impossible dates make
  the row `INVALID_ROW`.
- **Amounts:** rupees, with Western (`1,234,567`) or Indian (`12,34,567`) comma grouping. Prefixes
  `Rs`, `Rs.`, `INR`, `₹`, and `?` before a digit (cp1252 mangled `₹`) are stripped. A blank or a
  single `-` in a tax head means 0.
- **Normalisation & tolerance:** GSTIN trimmed & uppercased; `invoice_no` keeps only `A–Z 0–9`;
  tolerance is **₹1.00** inclusive per amount field.

### Sample input pairs (`inputs/samples/`)

| Sample folder | What it demonstrates |
|---------------|----------------------|
| [inputs/samples/01_rubric_example/](inputs/samples/01_rubric_example/) | Hand-computed 6-invoice rubric example (all core categories) |
| [inputs/samples/02_portal_headers/](inputs/samples/02_portal_headers/) | GST portal column headers (`Taxable Value (₹)`, `Cess(₹)`, etc.) |
| [inputs/samples/03_ambiguous_matches/](inputs/samples/03_ambiguous_matches/) | Tied edit-distance candidates (`AMBIGUOUS_MATCH`) + `PROBABLE_MATCH` |
| [inputs/samples/04_hostile_cell/](inputs/samples/04_hostile_cell/) | A supplier name containing an instruction; treated as plain data, totals unchanged |

---

## What you see

After reconciliation and approvals finish, the final Generative UI answer and judge view show:
1. **KPI cards & non-matched items** — exact `Decimal` totals with `file:row` refs and action outcomes.
2. **Chase these suppliers first** — top suppliers ranked by ITC at risk (`rank_suppliers`), with server-templated `Why`, `Next step`, action status, and `suppliers.csv` export. Action status 'proposed' = not executed by the server (it may have been denied in TrueForge).
3. **Audit check** — one-line hash-chain and checkpoint integrity result (`verify_audit`) plus a green **Audit intact** / red **Audit broken** badge in the judge view.

## Before a demo

```powershell
.\make.ps1 demo-start
```

One command, idempotent, ending in `READY`: it starts the pinned TrueForge, the MCP server and the judge view
(`http://127.0.0.1:8501`) if they are not running (it never stops a program that is not ours), backs up and
resets the demo state, runs `preflight` (which must print only `PASS`), and opens the judge view plus one
TrueForge chat per case. The live demo is then three steps per case: pick the judges' two files in the judge
view, paste the standard instruction it shows into that case's TrueForge chat, and approve, reject or answer
TrueForge's own cards. See [docs/DEMO_RUNBOOK.md](docs/DEMO_RUNBOOK.md).

## For judges: rubric & verification

- **Complete rubric (with worked 6-invoice Excel example):** **[docs/RUBRIC.md](docs/RUBRIC.md)**
- **Run offline unit & integration tests (551 tests):** `.\make.ps1 unit`
  Without the TrueForge install (npm ci), 540 pass and 11 are skipped (on macOS/Linux the 3 PowerShell wrapper tests are also skipped); with it, all 551 pass.
- **Run all committed cases (dry-run):** `.\make.ps1 test` (writes `outputs/runs/summary-<ts>.md`
  and `.json`)
- **Run unseen held-out cases (seeds ≥ 90000):** `.\make.ps1 heldout -N 5`
- **Verify audit hash chain:** `.\.venv\Scripts\python -m itc_guard.audit verify`
- **Rebuild the one-page brief from the committed evidence:** `.\.venv\Scripts\python -m pip install -r requirements-docs.txt`, then `.\.venv\Scripts\python scripts\build_pdfs.py --brief-only`
  (`docs/ITC_Guard_Slides.pdf` is exported from the pitch deck; do not regenerate it.)
- **Make a custom case:**
  `.\.venv\Scripts\python scripts\gen_case.py --name my_case --rows 120 --seed 7 --faults dup,taxhead,typo`

## Repository layout

| Path | What it holds |
|---|---|
| `itc_guard/` | The product: CSV/XLSX reading and normalisation, GSTIN checks, the ordered rules engine, SQLite store with hash-chained audit log, and the MCP server (`python -m itc_guard.server`) |
| `agent/` | The TrueForge agent's live instructions, the standard instruction and gateway model list; `agent/history/` keeps earlier prompt versions cited in `docs/RESULTS.md` |
| `viewer/` | Read-only Streamlit judge view (`.\make.ps1 viewer`) |
| `scripts/` | Operations: agent and gateway setup, TrueForge launcher, preflight, demo reset, case generator, live runners, pricing and the brief builder |
| `tests/` | Offline pytest suite (`.\make.ps1 unit`), including the independent oracle, generated and blind held-out fixtures |
| `qa/` | Release QA: red-team, differential oracle, mock judge day, fault injection and the finale audit |
| `cases/` | Committed test cases with `expected.json`, scored by `.\make.ps1 test` |
| `inputs/samples/` | The four sample input pairs from the input card |
| `docs/` | Rubric, runbook, results, platform notes, brief and slides; `docs/evidence/` holds raw run evidence and `docs/reports/` the QA reports |
| `tools/trueforge/` | Pinned TrueForge `0.189.0` (`package.json` + lockfile) |

Runtime state (`outputs/`, `inputs/judge_a`, `inputs/judge_b`), secrets (`.env`) and private material are gitignored.
