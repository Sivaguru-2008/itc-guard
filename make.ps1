<#
.SYNOPSIS
  ITC Guard task runner.  Usage:  .\make.ps1 demo-start | unit | cases | lint | serve | e2e <case> | demo-reset | pdfs | ...
.DESCRIPTION
  demo-start  the one pre-presentation command: start the pinned TrueForge, the MCP server and the viewer
              (each only if it is not already running; a port held by an unrelated program is never
              stopped), back up and reset the demo state (demo-reset), run preflight, and open the viewer
              plus one TrueForge chat tab per case. -NoReset keeps the current state (mid-demo restart of a
              crashed service); -NoBrowser opens no tabs. Exit 0 only when preflight passes.
  unit   run pytest
  cases  regenerate every synthetic case under cases/ (c00_rubric_example is hand-written and kept)
  lint   ruff check + ruff format --check, if ruff is installed
  serve  start the ITC Guard MCP server on http://127.0.0.1:8765/mcp
  e2e    run scripts/run_case.py --case <case> (forwards any extra flags, e.g. --dry-run, --approve none)
  demo-reset  back up outputs/itc.db + audit checkpoint, fresh empty DB and audit chain, empty
              inputs/judge_a + inputs/judge_b, restart the viewer (then run preflight)
  pdfs   regenerate the one-page brief and the slides PDF from the latest evidence
#>
param(
    [Parameter(Position = 0)][ValidateSet("demo-start", "unit", "cases", "lint", "serve", "e2e", "test", "heldout", "viewer", "preflight", "qa-local", "redteam", "audit", "demo-reset", "pdfs")][string]$Target = "unit",
    [Parameter(Position = 1)][string]$Case = "",
    [switch]$Live,
    [string]$Model = "",
    [int]$Reps = 1,
    [int]$N = 5,
    [double]$BudgetUsd = 0,
    [switch]$NoReset,
    [switch]$NoBrowser,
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

# Our three services, recognised by command line so nothing unrelated is ever stopped.
$Services = @{
    8790 = @{ Name = "TrueForge"; Pattern = "*\tools\trueforge\node_modules\@truefoundry\trueforge\dist\cli.js*" }
    8765 = @{ Name = "MCP server"; Pattern = "*-m itc_guard.server*" }
    8501 = @{ Name = "viewer"; Pattern = "*streamlit run viewer\app.py*" }
}

function Invoke-Py {
    # Run a batch Python script; its exit code lands in $script:PyExit. Windows PowerShell 5.1 turns
    # every native stderr line into an ErrorRecord when output is redirected (a terminal tool, Tee-Object,
    # CI), and with $ErrorActionPreference = "Stop" the first one aborts the wrapper -- preflight, audit
    # and redteam all log HTTP requests on stderr. Here stderr is merged and each line is passed on as plain
    # text (still on the pipeline, so Tee-Object and filters work); only the script's exit code decides.
    # PYTHONUNBUFFERED flushes each line as it is printed. A simple function (no param block), so
    # arguments such as -m reach Python untouched via $args.
    $PyArgs = @($args)
    $savedPref, $savedBuf = $ErrorActionPreference, $env:PYTHONUNBUFFERED
    $ErrorActionPreference = "Continue"
    $env:PYTHONUNBUFFERED = "1"
    Push-Location $Root
    try {
        & $Py @PyArgs 2>&1 | ForEach-Object { "$_" }
        $script:PyExit = $LASTEXITCODE
    } finally {
        Pop-Location
        $env:PYTHONUNBUFFERED = $savedBuf
        $ErrorActionPreference = $savedPref
    }
}

function Get-PortOwner([int]$Port) {
    # "free", "ours" or "foreign" (+ pid and command line) for whatever listens on $Port.
    $conns = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($conns.Count -eq 0) { return @{ State = "free" } }
    $procId = ($conns | Select-Object -ExpandProperty OwningProcess -First 1)
    $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue).CommandLine
    $ours = $cmd -and ($cmd -like $Services[$Port].Pattern)
    if ($ours -and $Port -eq 8790) { $ours = $cmd -like "*$Root\tools\trueforge*" }  # this checkout's pin only
    return @{ State = $(if ($ours) { "ours" } else { "foreign" }); Pid = $procId; Cmd = $cmd }
}

function Assert-NotForeign([int]$Port) {
    $o = Get-PortOwner $Port
    if ($o.State -eq "foreign") {
        throw ("port $Port ($($Services[$Port].Name)) is held by an unrelated program, pid $($o.Pid): " +
            "$($o.Cmd). It was NOT stopped. Close it yourself, then re-run.")
    }
    return $o
}

function Stop-Port([int]$Port) {
    # Stop OUR service on $Port (MCP server 8765, viewer 8501) so it releases outputs\itc.db.
    # Refuses (throws) when the listener is not ours.
    $o = Assert-NotForeign $Port
    if ($o.State -ne "ours") { return }
    Stop-Process -Id $o.Pid -Force -ErrorAction SilentlyContinue
    for ($i = 0; $i -lt 20; $i++) {
        if (-not (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) { return }
        Start-Sleep -Milliseconds 500
    }
    throw "port $Port still in use 10 s after stopping pid $($o.Pid)"
}

function Wait-Http([string]$Url, [int]$Seconds) {
    for ($i = 0; $i -lt $Seconds; $i++) {
        try {
            if ((Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 2).StatusCode -eq 200) { return $true }
        } catch { Start-Sleep -Seconds 1 }
    }
    return $false
}

function Start-TrueForge {
    $o = Assert-NotForeign 8790
    if ($o.State -eq "ours") { Write-Output "trueforge: already running (pid $($o.Pid)), left as is"; return }
    & (Join-Path $Root "scripts\start_trueforge.ps1") -Background | Out-Null
    if (Wait-Http "http://127.0.0.1:8790/healthz" 90) { Write-Output "trueforge: started on http://localhost:8790" }
    else { throw "TrueForge did not answer /healthz within 90 s (see outputs\trueforge.log.err)" }
}

function Start-Mcp {
    # Start the ITC Guard MCP server in the background (same as .\make.ps1 serve) unless ours already runs.
    $o = Assert-NotForeign 8765
    if ($o.State -eq "ours") { Write-Output "mcp: already running (pid $($o.Pid)), left as is"; return }
    $log = Join-Path $Root "outputs\mcp.log"
    Start-Process -FilePath $Py -WorkingDirectory $Root -WindowStyle Hidden `
        -ArgumentList @("-m", "itc_guard.server") -RedirectStandardOutput $log -RedirectStandardError "$log.err"
    for ($i = 0; $i -lt 30; $i++) {
        if (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue) {
            Write-Output "mcp: started on http://127.0.0.1:8765/mcp"
            return
        }
        Start-Sleep -Seconds 1
    }
    throw "mcp: did not listen on :8765 within 30 s (see outputs\mcp.log.err)"
}

function Start-Viewer {
    $o = Assert-NotForeign 8501
    if ($o.State -eq "ours") { Write-Output "viewer: already running (pid $($o.Pid)), left as is"; return }
    $log = Join-Path $Root "outputs\viewer.log"
    # Loopback only: the viewer accepts file uploads into inputs\judge_a and inputs\judge_b.
    Start-Process -FilePath $Py -WorkingDirectory $Root -WindowStyle Hidden `
        -ArgumentList @("-m", "streamlit", "run", "viewer\app.py", "--server.headless", "true", "--server.port", "8501",
            "--server.address", "127.0.0.1", "--browser.gatherUsageStats", "false") `
        -RedirectStandardOutput $log -RedirectStandardError "$log.err"
    if (Wait-Http "http://127.0.0.1:8501" 45) { Write-Output "viewer: started on http://127.0.0.1:8501"; return }
    throw "viewer: did not answer on :8501 within 45 s (see outputs\viewer.log.err)"
}

switch ($Target) {
    "demo-start" {
        # The single pre-presentation command (docs/DEMO_RUNBOOK.md, part A). Idempotent: a service that is
        # already running (and is ours) is left alone; demo-reset backs everything up before it empties it.
        New-Item -ItemType Directory -Force (Join-Path $Root "outputs") | Out-Null
        try {
            Start-TrueForge
            if ($NoReset) {
                Write-Output "state: kept (-NoReset)"
            } else {
                Stop-Port 8501
                Stop-Port 8765
                Invoke-Py scripts\demo_reset.py
                $code = $script:PyExit
                if ($code -ne 0) { throw "demo_reset.py failed (exit $code)" }
            }
            Start-Mcp
            Start-Viewer
        } catch {
            Write-Output "NOT READY: $($_.Exception.Message)"
            exit 1
        }
        $pf = @("scripts\preflight.py")
        if ($NoReset) { $pf += "--keep-state" }
        Invoke-Py @pf @Rest
        $code = $script:PyExit
        if ($code -ne 0) {
            Write-Output "NOT READY: preflight reported FAIL above. Fix it, then run .\make.ps1 demo-start again."
            exit $code
        }
        if (-not $NoBrowser) {
            Start-Process "http://127.0.0.1:8501"                       # viewer: Normal case / Hard case tabs
            # The agent's own page, not TrueForge's "New Chat" (/?try_agent_name=), which is a plain chat on the
            # default model with no MCP tools and no approvals.
            Start-Process "http://localhost:8790/agents/itc-guard"  # TrueForge itc-guard chat, normal case
            Start-Process "http://localhost:8790/agents/itc-guard"  # TrueForge itc-guard chat, hard case
        }
        Write-Output "READY: TrueForge http://localhost:8790 | MCP http://127.0.0.1:8765/mcp | viewer http://127.0.0.1:8501"
        exit 0
    }
    "demo-reset" {
        # Back up outputs/itc.db + audit checkpoint to outputs/backups/<ts>/, fresh DB + audit chain,
        # empty inputs/judge_a and inputs/judge_b, restart the viewer and the MCP server (both hold the DB
        # open on Windows). Then run: .\make.ps1 preflight
        Stop-Port 8501
        Stop-Port 8765
        Invoke-Py scripts\demo_reset.py
        $code = $script:PyExit
        Start-Mcp
        if ($code -ne 0) { exit $code }
        Start-Viewer
        exit 0
    }
    "pdfs" {
        # Regenerate docs/ITC_Guard_Brief.pdf (1 page) and docs/ITC_Guard_Slides.pdf (<= 6 slides).
        Invoke-Py scripts\build_pdfs.py @Rest
        exit $script:PyExit
    }
    "audit" {
        Invoke-Py -m qa.finale_audit @Rest
        exit $script:PyExit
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
        # Prefer the project venv's ruff; fall back to one on PATH.
        $Ruff = Join-Path $Root ".venv\Scripts\ruff.exe"
        if (-not (Test-Path $Ruff)) { $Ruff = (Get-Command ruff -ErrorAction SilentlyContinue).Source }
        if (-not $Ruff) {
            Write-Output "ruff not installed; skipping lint (.venv\Scripts\python.exe -m pip install ruff)"
            exit 0
        }
        Push-Location $Root
        try {
            & $Ruff check .
            $check = $LASTEXITCODE
            & $Ruff format --check .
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
        # The suite's MCP server logs on stderr; under PS 5.1 a redirected stderr line is a
        # terminating NativeCommandError when ErrorActionPreference is Stop. The exit code decides.
        $ErrorActionPreference = "Continue"
        try {
            & $Py @argv
            exit $LASTEXITCODE
        } finally { $ErrorActionPreference = "Stop"; Pop-Location }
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
        Invoke-Py scripts\preflight.py @Rest
        exit $script:PyExit
    }
    "qa-local" {
        Invoke-Py scripts\qa_local.py @Rest
        exit $script:PyExit
    }
    "redteam" {
        Invoke-Py -m qa.redteam @Rest
        exit $script:PyExit
    }
}
