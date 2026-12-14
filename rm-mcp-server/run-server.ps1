# run-server.ps1 - start the MCP server with everything it needs.
#
# Every value below has to be in this window before the process starts: a
# running process keeps the environment it was born with.

$ErrorActionPreference = "Stop"

$env:MCP_TRANSPORT = "http"
$env:MCP_PORT = "8093"
$env:WEALTH_MCP_SQLITE_PATH = "C:\Users\2374827\RM POC GITHUB\digital-wealth-rm-assistant-ai-agents-1\test.db"
$env:WEALTH_MCP_RM_ID = "1001"

if (-not (Test-Path $env:WEALTH_MCP_SQLITE_PATH)) {
    throw "Database not found: $env:WEALTH_MCP_SQLITE_PATH"
}

$listener = Get-NetTCPConnection -LocalPort 8093 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    foreach ($processId in ($listener | Select-Object -ExpandProperty OwningProcess -Unique)) {
        Write-Host "stopping the old server, pid=$processId"
        Stop-Process -Id $processId -Force
    }
    Start-Sleep -Seconds 1
}

Write-Host "database: $env:WEALTH_MCP_SQLITE_PATH"
Write-Host "rm:       $env:WEALTH_MCP_RM_ID"
Write-Host "transport: $env:MCP_TRANSPORT on port $env:MCP_PORT"

python -m wealth_mcp
