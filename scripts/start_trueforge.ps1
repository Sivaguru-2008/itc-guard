# Start TrueForge in local mode with the outbound URL guard allowing our localhost MCP server.
# OUTBOUND_URL_ALLOWED_HOSTS is parsed as a JSON string array
# (refs/trueforge/packages/trueforge/src/config.ts, parseJsonStringArrayEnv).
$ErrorActionPreference = 'Stop'
$env:OUTBOUND_URL_ALLOWED_HOSTS = '["localhost","127.0.0.1"]'
# Prefer IPv4 DNS first on Windows so Node fetch does not hit 5s IPv6 connect timeouts.
$env:NODE_OPTIONS = if ($env:NODE_OPTIONS) { "$env:NODE_OPTIONS --dns-result-order=ipv4first" } else { "--dns-result-order=ipv4first" }
Write-Host "OUTBOUND_URL_ALLOWED_HOSTS=$env:OUTBOUND_URL_ALLOWED_HOSTS"
Write-Host "TrueForge UI/API: http://localhost:8790"
npx --yes @truefoundry/trueforge@latest @args
