# Start TrueForge in local mode with the outbound URL guard allowing our localhost MCP server.
# OUTBOUND_URL_ALLOWED_HOSTS is parsed as a JSON string array
# (refs/trueforge/packages/trueforge/src/config.ts, parseJsonStringArrayEnv).
$ErrorActionPreference = 'Stop'
$env:OUTBOUND_URL_ALLOWED_HOSTS = '["localhost","127.0.0.1"]'
Write-Host "OUTBOUND_URL_ALLOWED_HOSTS=$env:OUTBOUND_URL_ALLOWED_HOSTS"
Write-Host "TrueForge UI/API: http://localhost:8790"
npx --yes @truefoundry/trueforge@latest @args
