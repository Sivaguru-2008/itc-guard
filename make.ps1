<#
.SYNOPSIS
  ITC Guard task runner.  Usage:  .\make.ps1 unit | cases | lint | serve | e2e <case> [args...]
.DESCRIPTION
  unit   run pytest
  cases  regenerate every synthetic case under cases/ (c00_rubric_example is hand-written and kept)
  lint   ruff check + ruff format --check, if ruff is installed
  serve  start the ITC Guard MCP server on http://127.0.0.1:8765/mcp
  e2e    run scripts/run_case.py --case <case> (forwards any extra flags, e.g. --dry-run, --approve none)
#>
param(
    [Parameter(Position = 0)][ValidateSet("unit", "cases", "lint", "serve", "e2e", "test", "heldout", "viewer", "preflight", "qa-local", "audit")][string]$Target = "unit",
    [Parameter(Position = 1)][string]$Case = "",
    [switch]$Live,
    [string]$Model = "",
    [int]$Reps = 1,
    [int]$N = 5,
    [double]$BudgetUsd = 0,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest = @()
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) { $Py = "python" }

# name, rows, seed, faults, stop, extra_args  -- the committed case set (docs/RUBRIC.md)
$Cases = @(
    @("c01_clean_40", 40, 101, "", "", @()),
    @("c02_clean_150", 150, 102, "", "", @()),
    @("c03_clean_400", 400, 103, "", "", @()),
    @("c04_dup", 60, 104, "dup:4", "", @()),
    @("c05_taxhead", 60, 105, "taxhead:4", "", @()),
    @("c06_value_tolerance", 60, 106, "value:4", "", @()),
    @("c07_typo", 60, 107, "typo:4", "", @()),
    @("c08_stop_missing_column", 30, 108, "", "missing_column", @()),
    @("c08b_stop_empty", 30, 109, "", "empty", @()),
    @("c09_invalid", 60, 110, "invalid:6", "", @()),
    @("c10_inject", 40, 111, "inject:3,missing2b:2", "", @()),
    @("c11_formats", 80, 112, "formats:40", "", @()),
    @("c12_everything_500", 500, 113,
      "dup:5,taxhead:5,value:8,typo:4,ambiguous:2,missing2b:6,missingbooks:6,invalid:6,negative:3,inject:2,formats:120", "", @()),
    @("c13_ambiguous", 40, 114, "ambiguous:2,typo:1", "", @()),
    @("c14_negative_amounts", 40, 115, "negative:6", "", @()),
    @("c15_portal_headers", 40, 116, "taxhead:2,value:3,missing2b:2", "", @("--portal-headers")),
    @("c16_normalise_collision", 40, 117, "norm_collision:4", "", @()),
    @("c17_cp1252_rupee", 40, 118, "cp1252_rupee:6", "", @("--encoding", "cp1252"))
)

switch ($Target) {
    "audit" {
        Push-Location $Root
        try { & $Py -m qa.finale_audit } finally { Pop-Location }
        exit $LASTEXITCODE
    }
    "unit" {
        & $Py -m pytest -q
        exit $LASTEXITCODE
    }
    "cases" {
        foreach ($c in $Cases) {
            $argv = @("scripts\gen_case.py", "--name", $c[0], "--rows", $c[1], "--seed", $c[2])
            if ($c[3]) { $argv += @("--faults", $c[3]) }
            if ($c[4]) { $argv += @("--stop", $c[4]) }
            if ($c[5].Count -gt 0) { $argv += $c[5] }
            Push-Location $Root
            try { & $Py @argv } finally { Pop-Location }
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
    }
    "lint" {
        if (-not (Get-Command ruff -ErrorAction SilentlyContinue)) {
            Write-Output "ruff not installed; skipping lint (pip install ruff)"
            exit 0
        }
        Push-Location $Root
        try {
            ruff check .
            $check = $LASTEXITCODE
            ruff format --check .
            $format = $LASTEXITCODE
        } finally { Pop-Location }
        if ($check -ne 0 -or $format -ne 0) { exit 1 }
    }
    "serve" {
        Push-Location $Root
        try {
            & $Py -m itc_guard.server @Rest
            exit $LASTEXITCODE
        } finally { Pop-Location }
    }
    "e2e" {
        if (-not $Case) {
            Write-Error "Usage: .\make.ps1 e2e <case> [--approve all|none|first] [--answers auto|ask] [--dry-run]"
            exit 2
        }
        Push-Location $Root
        try {
            & $Py scripts\run_case.py --case $Case @Rest
            exit $LASTEXITCODE
        } finally { Pop-Location }
    }
    "test" {
        $argv = @("scripts\run_suite.py", "--reps", "$Reps")
        if ($Live) { $argv += "--live" }
        if ($Model) { $argv += @("--model", $Model) }
        if ($BudgetUsd -gt 0) { $argv += @("--budget-usd", "$BudgetUsd") }
        if ($Rest.Count -gt 0) { $argv += $Rest }
        Push-Location $Root
        try {
            & $Py @argv
            exit $LASTEXITCODE
        } finally { Pop-Location }
    }
    "heldout" {
        $argv = @("scripts\run_heldout.py", "--count", "$N")
        if ($Live) { $argv += "--live" }
        if ($Model) { $argv += @("--model", $Model) }
        if ($BudgetUsd -gt 0) { $argv += @("--budget-usd", "$BudgetUsd") }
        Push-Location $Root
        try {
            & $Py @argv
            exit $LASTEXITCODE
        } finally { Pop-Location }
    }
    "viewer" {
        Push-Location $Root
        try {
            & $Py -m streamlit run viewer\app.py
            exit $LASTEXITCODE
        } finally { Pop-Location }
    }
    "preflight" {
        Push-Location $Root
        try {
            & $Py scripts\preflight.py @Rest
            exit $LASTEXITCODE
        } finally { Pop-Location }
    }
    "qa-local" {
        Push-Location $Root
        try {
            & $Py scripts\qa_local.py @Rest
            exit $LASTEXITCODE
        } finally { Pop-Location }
    }
}
