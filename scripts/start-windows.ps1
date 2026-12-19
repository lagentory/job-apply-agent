<#
.SYNOPSIS
  Start Job Apply Agent on Windows (after scripts\setup-windows.ps1): the agent and the web app at
  http://localhost:8765, opened in your browser. Keep this window open while it works; close it (or Ctrl+C) to stop.

.PARAMETER NoOpen Don't open the web app in your browser.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\start-windows.ps1
#>
[CmdletBinding()]
param([switch]$NoOpen)

$ErrorActionPreference = 'Continue'
Set-Location (Split-Path -Parent $PSScriptRoot)
$Url = 'http://localhost:8765'
$jobagent = Join-Path (Get-Location) '.venv\Scripts\jobagent.exe'
if (-not (Test-Path $jobagent)) {
    Write-Host 'Not installed yet. Run first: powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1' -ForegroundColor Red
    exit 1
}
try {
    Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 'http://127.0.0.1:8765/api/session' | Out-Null
    Write-Host "The agent is already running: $Url" -ForegroundColor Yellow
    if (-not $NoOpen) { Start-Process $Url }
    exit 0
} catch { }

# Job Agent Chrome's debug port (scripts\install-chrome-launcher.ps1) and the model cache inside data\.
if (-not $env:JOBAGENT_CDP_URL) { $env:JOBAGENT_CDP_URL = 'http://127.0.0.1:9222' }
if (-not $env:HF_HOME) { $env:HF_HOME = Join-Path (Get-Location) 'data\cache\huggingface' }

if (-not $NoOpen) {
    # Open the browser once the web app answers (in the background, so the agent's log stays in this window).
    Start-Process powershell -WindowStyle Hidden -ArgumentList @('-NoProfile', '-Command',
        "foreach (`$i in 1..90) { try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8765/api/session' | Out-Null; Start-Process '$Url'; break } catch { Start-Sleep 1 } }")
}
Write-Host "Starting the agent: $Url  (keep this window open; close it or press Ctrl+C to stop)" -ForegroundColor Cyan
& $jobagent ui
