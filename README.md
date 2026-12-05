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

**Windows (PowerShell):**

```powershell
git clone <repo-url> itc-guard
cd itc-guard
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env      # fill in ITC_MODEL=<provider>/<model> for live TrueForge runs
.\make.ps1 unit                  # run full pytest suite (no LLM needed)
.\make.ps1 test                  # run dry-run end-to-end suite over all 19 cases (no LLM needed)
```

**macOS / Linux (bash equivalent):**

```bash
git clone <repo-url> itc-guard
cd itc-guard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env             # fill in ITC_MODEL=<provider>/<model> for live TrueForge runs
.venv/bin/python -m pytest -q
.venv/bin/python scripts/run_suite.py
```

**Live TrueForge run (after setting `ITC_MODEL` in `.env`):**

```powershell
.\scripts\start_trueforge.ps1    # terminal 1: TrueForge UI/API on http://localhost:8790
.\make.ps1 serve                 # terminal 2: MCP server on http://127.0.0.1:8765/mcp
.\.venv\Scripts\python scripts\setup_agent.py
.\make.ps1 test -Live            # or: .\make.ps1 e2e c00_rubric_example
.\make.ps1 viewer                # optional: read-only Streamlit outbox/ledger/audit viewer
```

---

## Input card

- **Files:** `purchase_register.csv` (books) and `gstr2b.csv` (2B B2B section) for one buyer GSTIN
  and one month.
- **Columns:** either canonical names (`gstin, supplier_name, invoice_no, invoice_date,
  taxable_value, igst, cgst, sgst`, optional `cess`) or GST portal headers (`GSTIN of supplier`,
  `Trade/Legal name`, `Invoice number`, `Invoice Date`, `Taxable Value (₹)`, `Integrated Tax(₹)`,
  `Central Tax(₹)`, `State/UT Tax(₹)`, optional `Cess(₹)`), matched case-, space-, and
  `₹`/`Rs`-insensitively.
- **Limits:** at most **500 data rows** and **2 MB** per file. Encoding: UTF-8 (BOM ok) with
  Windows-1252 (`cp1252`) fallback.
- **Dates & amounts:** `YYYY-MM-DD` or `DD-MM-YYYY` (day-first, never month-first). Commas and
  prefixes `Rs`, `Rs.`, `INR`, `₹`, and `?` before a digit (cp1252 mangled `₹`) are stripped.
- **Normalisation & tolerance:** GSTIN trimmed & uppercased; `invoice_no` keeps only `A–Z 0–9`;
  tolerance is **₹1.00** inclusive per amount field.

### Sample input pairs (`inputs/samples/`)

| Sample folder | What it demonstrates |
|---------------|----------------------|
| [inputs/samples/01_rubric_example/](inputs/samples/01_rubric_example/) | Hand-computed 6-invoice rubric example (all core categories) |
| [inputs/samples/02_portal_headers/](inputs/samples/02_portal_headers/) | GST portal column headers (`Taxable Value (₹)`, `Cess(₹)`, etc.) |
| [inputs/samples/03_ambiguous_matches/](inputs/samples/03_ambiguous_matches/) | Tied edit-distance candidates (`AMBIGUOUS_MATCH`) + `PROBABLE_MATCH` |

---

## For judges: rubric & verification

- **Complete rubric (with worked 6-invoice Excel example):** **[docs/RUBRIC.md](docs/RUBRIC.md)**
- **Run all committed cases (dry-run):** `.\make.ps1 test` (writes `outputs/runs/summary-<ts>.md`
  and `.json`)
- **Run unseen held-out cases (seeds ≥ 90000):** `.\make.ps1 heldout -N 5`
- **Verify audit hash chain:** `.\.venv\Scripts\python -m itc_guard.audit verify`
- **Make a custom case:**
  `.\.venv\Scripts\python scripts\gen_case.py --name my_case --rows 120 --seed 7 --faults dup,taxhead,typo`
