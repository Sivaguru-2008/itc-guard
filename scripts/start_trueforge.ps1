# Start the pinned TrueForge (tools/trueforge, exact version in its package.json + lockfile) in local mode.
# Runs dist/cli.js with node directly: no npx, so no npx cache lock (npm ECOMPROMISED) and no silent upgrade.
# OUTBOUND_URL_ALLOWED_HOSTS is parsed as a JSON string array
# (refs/trueforge/packages/trueforge/src/config.ts, parseJsonStringArrayEnv).
# GET /healthz returns {"status":"ok","version":...} (dist/main.js, app.get("/healthz")); preflight compares it
# with the pinned version.
#
#   .\scripts\start_trueforge.ps1               foreground (README setup; Ctrl+C stops it)
#   .\scripts\start_trueforge.ps1 -Background   used by .\make.ps1 demo-start: Start-Process node directly
#                                               (a hidden `powershell -File` wrapper died silently twice in
#                                               Phase 8), log in outputs\trueforge.log, returns at once.
param(
    [switch]$Background,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest = @()
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Pin = Join-Path $Root 'tools\trueforge'
$Cli = Join-Path $Pin 'node_modules\@truefoundry\trueforge\dist\cli.js'
if (-not (Test-Path $Cli)) {
    Write-Host "Installing pinned TrueForge into tools\trueforge (npm ci) ..."
    & npm ci --ignore-scripts --prefix $Pin --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "npm ci failed in tools\trueforge" }
}
$Version = (Get-Content (Join-Path $Pin 'node_modules\@truefoundry\trueforge\package.json') -Raw | ConvertFrom-Json).version
$Launch = @{
    OUTBOUND_URL_ALLOWED_HOSTS = '["localhost","127.0.0.1"]'
    # Prefer IPv4 DNS first on Windows so Node fetch does not hit 5s IPv6 connect timeouts.
    NODE_OPTIONS = '--dns-result-order=ipv4first'
    # Ride out short network blips on the model gateway. Defaults are a 5 s connect timeout and 2 retries
    # (trueforge-core dist/core/util/outboundFetch.js DEFAULT_MODEL_HTTP_*; env keys read in dist/main.js
    # config, MODEL_HTTP_CONNECT_TIMEOUT_MS / MODEL_HTTP_MAX_RETRIES). Only connect timeouts are retried for
    # model calls (ssrfGuard.js transportRetryReason), so a request is never replayed after the gateway got it.
    # Phase 8: session 01m9fmp6vwypay9vv20rsdsb75 (c13) ended its turn on a 3 x 5 s connect timeout.
    MODEL_HTTP_CONNECT_TIMEOUT_MS = '15000'
    MODEL_HTTP_MAX_RETRIES = '5'
    # Default 20 s (DEFAULT_MODEL_HTTP_HEADERS_TIMEOUT_MS) ended long 500-row turns with "Headers Timeout Error".
    MODEL_HTTP_HEADERS_TIMEOUT_MS = '120000'
}
# DNS retries + last-good-answer fallback, and replay of model requests the gateway dropped ("other side closed",
# ECONNRESET, 502/504/52x). Preloaded with node -r; TrueForge's own files are untouched. See the file's header.
$Resilience = Join-Path $PSScriptRoot 'trueforge_resilience.cjs'
if (-not (Test-Path $Resilience)) { throw "missing $Resilience" }
$NodeArgs = @('-r', $Resilience, $Cli)
$Saved = @{}
foreach ($k in $Launch.Keys) {
    $Saved[$k] = [Environment]::GetEnvironmentVariable($k, 'Process')
    [Environment]::SetEnvironmentVariable($k, $Launch[$k], 'Process')
}
Write-Host "TrueForge v$Version (pinned) | NODE_OPTIONS=$env:NODE_OPTIONS | OUTBOUND_URL_ALLOWED_HOSTS=$env:OUTBOUND_URL_ALLOWED_HOSTS | model connect ${env:MODEL_HTTP_CONNECT_TIMEOUT_MS}ms x$($env:MODEL_HTTP_MAX_RETRIES) retries, headers ${env:MODEL_HTTP_HEADERS_TIMEOUT_MS}ms | preload trueforge_resilience.cjs"
Write-Host "TrueForge UI/API: http://localhost:8790"
if ($Background) {
    $Out = Join-Path $Root 'outputs'
    New-Item -ItemType Directory -Force $Out | Out-Null
    $Log = Join-Path $Out 'trueforge.log'
    try {
        # node inherits the variables set above from this process; quote the path (the repo path has a space).
        $Quoted = @('-r', "`"$Resilience`"", "`"$Cli`"")
        $p = Start-Process -FilePath 'node' -ArgumentList ($Quoted + $Rest) -WorkingDirectory $Root `
            -WindowStyle Hidden -RedirectStandardOutput $Log -RedirectStandardError "$Log.err" -PassThru
    } finally {
        foreach ($k in $Launch.Keys) { [Environment]::SetEnvironmentVariable($k, $Saved[$k], 'Process') }
    }
    Write-Host "TrueForge started in the background (pid $($p.Id)); log outputs\trueforge.log"
    exit 0
}
& node @NodeArgs @Rest
exit $LASTEXITCODE
