# Start the pinned TrueForge (tools/trueforge, exact version in its package.json + lockfile) in local mode.
# Runs dist/cli.js with node directly: no npx, so no npx cache lock (npm ECOMPROMISED) and no silent upgrade.
# OUTBOUND_URL_ALLOWED_HOSTS is parsed as a JSON string array
# (refs/trueforge/packages/trueforge/src/config.ts, parseJsonStringArrayEnv).
# GET /healthz returns {"status":"ok","version":...} (dist/main.js, app.get("/healthz")); preflight compares it
# with the pinned version.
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
$env:OUTBOUND_URL_ALLOWED_HOSTS = '["localhost","127.0.0.1"]'
# Prefer IPv4 DNS first on Windows so Node fetch does not hit 5s IPv6 connect timeouts.
$env:NODE_OPTIONS = '--dns-result-order=ipv4first'
# Ride out short network blips on the model gateway. Defaults are a 5 s connect timeout and 2 retries
# (trueforge-core dist/core/util/outboundFetch.js DEFAULT_MODEL_HTTP_*; env keys read in dist/main.js
# config, MODEL_HTTP_CONNECT_TIMEOUT_MS / MODEL_HTTP_MAX_RETRIES). Only connect timeouts are retried for
# model calls (ssrfGuard.js transportRetryReason), so a request is never replayed after the gateway got it.
# Phase 8: session 01m9fmp6vwypay9vv20rsdsb75 (c13) ended its turn on a 3 x 5 s connect timeout.
$env:MODEL_HTTP_CONNECT_TIMEOUT_MS = '15000'
$env:MODEL_HTTP_MAX_RETRIES = '5'
Write-Host "TrueForge v$Version (pinned) | NODE_OPTIONS=$env:NODE_OPTIONS | OUTBOUND_URL_ALLOWED_HOSTS=$env:OUTBOUND_URL_ALLOWED_HOSTS | model connect ${env:MODEL_HTTP_CONNECT_TIMEOUT_MS}ms x$($env:MODEL_HTTP_MAX_RETRIES) retries"
Write-Host "TrueForge UI/API: http://localhost:8790"
& node $Cli @args
exit $LASTEXITCODE
