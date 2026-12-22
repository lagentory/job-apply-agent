<#
.SYNOPSIS
  Install and start Job Apply Agent on Windows, without Docker: Python packages (uv fetches Python itself), the web
  app, Job Agent Chrome, your user, a Chrome check, then the agent and the web app at http://localhost:8765.
  Safe to run again: it keeps your data and user. Needs Google Chrome and Node.js 20.19 or later.
  To start the agent again later: scripts\start-windows.ps1. To install with Docker instead:
  scripts\docker-setup-windows.ps1 (use one or the other, not both at once).

.PARAMETER SkipChrome Don't (re)create or start Job Agent Chrome.
.PARAMETER NoStart    Install only; don't start the agent at the end.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1
#>
[CmdletBinding()]
param(
    [switch]$SkipChrome,
    [switch]$NoStart
)

# Native commands (uv, npm) report failure through $LASTEXITCODE; 'Stop' would turn their progress output on stderr
# into errors in Windows PowerShell 5.1.
$ErrorActionPreference = 'Continue'
Set-Location (Split-Path -Parent $PSScriptRoot)
$UserId = if ($env:JOBAGENT_USER) { $env:JOBAGENT_USER } else { 'default' }
$UvVersion = '0.13.13'

function Write-Step([string]$Text) { Write-Host ''; Write-Host "==> $Text" -ForegroundColor Cyan }
function Stop-Setup([string]$Text) { Write-Host $Text -ForegroundColor Red; exit 1 }

Write-Step 'Checking what this needs'
# Something already answering on 8765 (the agent from an earlier run, or the Docker container) shares data\:
# two copies must never run at once.
try {
    Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 'http://127.0.0.1:8765/api/session' | Out-Null
    Stop-Setup ('The agent is already running on http://localhost:8765 (an earlier start, or the Docker container). ' +
                'Stop it first: close its window, or run: docker compose stop')
} catch { }
$node = Get-Command node -ErrorAction SilentlyContinue
$nodeOk = $false
if ($node) {
    $v = ((& node --version) -replace '^v', '').Split('.')
    $nodeOk = ([int]$v[0] -gt 20) -or ([int]$v[0] -eq 20 -and [int]$v[1] -ge 19)
}
if (-not $nodeOk) {
    Stop-Setup ('Node.js 20.19 or later is needed to build the web app. Install the LTS version from ' +
                'https://nodejs.org (or run: winget install OpenJS.NodeJS.LTS), open a new PowerShell, and run this again.')
}
Write-Host "Node.js $(& node --version) found."

$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) { $uv = $uv.Source }
elseif (Test-Path "$env:USERPROFILE\.local\bin\uv.exe") { $uv = "$env:USERPROFILE\.local\bin\uv.exe" }
else {
    Write-Step "Installing uv $UvVersion (Python's package manager, into your user folder; no admin rights)"
    & powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/$UvVersion/install.ps1 | iex"
    $uv = "$env:USERPROFILE\.local\bin\uv.exe"
    if (-not (Test-Path $uv)) { Stop-Setup 'Could not install uv (see above). See https://docs.astral.sh/uv/ to install it by hand.' }
}
Write-Host "uv found: $uv"

Write-Step 'Installing the Python packages (the first time downloads Python and about 300 MB; a few minutes)'
& $uv sync --frozen --extra ui --extra otel --extra embeddings
if ($LASTEXITCODE -ne 0) { Stop-Setup 'Installing the Python packages failed (see above).' }

Write-Step 'Building the web app'
Push-Location web-ui
& npm.cmd ci --no-audit --no-fund
if ($LASTEXITCODE -eq 0) { & npm.cmd run build }
$built = $LASTEXITCODE
Pop-Location
if ($built -ne 0) { Stop-Setup 'Building the web app failed (see above).' }

if (-not $SkipChrome) {
    Write-Step 'Job Agent Chrome'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'install-chrome-launcher.ps1') -Launch
    if ($LASTEXITCODE -ne 0) { Stop-Setup 'Could not set up Job Agent Chrome (see above).' }
}

Write-Step 'Your data folder'
New-Item -ItemType Directory -Force 'data' | Out-Null
Write-Host "Data is kept in $(Join-Path (Get-Location) 'data')"

$jobagent = Join-Path (Get-Location) '.venv\Scripts\jobagent.exe'
if (-not $env:JOBAGENT_CDP_URL) { $env:JOBAGENT_CDP_URL = 'http://127.0.0.1:9222' }
if (-not $env:HF_HOME) { $env:HF_HOME = Join-Path (Get-Location) 'data\cache\huggingface' }
if (-not (Test-Path (Join-Path 'data\users' (Join-Path $UserId 'preferences.yaml')))) {
    Write-Step "Creating your user ($UserId)"
    & $jobagent init
    if ($LASTEXITCODE -ne 0) { Stop-Setup 'Could not create your user (see above).' }
} else {
    Write-Step "Your user ($UserId) already exists: kept as it is"
}

Write-Step 'Checking the agent can reach Job Agent Chrome'
& $jobagent browser check
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Not reachable yet: open "Job Agent Chrome" from the desktop. The agent waits for it.' -ForegroundColor Yellow
}

Write-Step 'Installed'
Write-Host 'Next, in the web app (http://localhost:8765):'
Write-Host '  1. Settings > AI models: choose your models, then add an account: paste its API key, Test, Save.'
Write-Host '  2. Profile > Resume: add your resume and approve the profile.'
Write-Host '  3. Profile > Job targets: add the titles and places you want.'
Write-Host '  4. Settings: check the daily limits.'
Write-Host 'To start the agent again later (after closing it or restarting your PC):'
Write-Host '  powershell -ExecutionPolicy Bypass -File scripts\start-windows.ps1'
if (-not $NoStart) {
    & (Join-Path $PSScriptRoot 'start-windows.ps1')
}
