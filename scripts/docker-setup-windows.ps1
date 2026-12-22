<#
.SYNOPSIS
  Install with Docker on Windows in one go: Job Agent Chrome, build the image, create your user, start the
  container, check it can reach Chrome, and open the web app. Safe to run again: it keeps your data and user.
  The default install runs without Docker: scripts\setup-windows.ps1. Use one or the other, not both at once.

.PARAMETER SkipChrome Don't (re)create or start Job Agent Chrome.
.PARAMETER NoOpen     Don't open the web app in your browser at the end.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\docker-setup-windows.ps1
#>
[CmdletBinding()]
param(
    [switch]$SkipChrome,
    [switch]$NoOpen
)

# Native commands (docker) report failure through $LASTEXITCODE; 'Stop' would turn their progress output on stderr
# into errors in Windows PowerShell 5.1.
$ErrorActionPreference = 'Continue'
Set-Location (Split-Path -Parent $PSScriptRoot)
$UserId = if ($env:JOBAGENT_USER) { $env:JOBAGENT_USER } else { 'default' }
$Url = 'http://localhost:8765'

function Write-Step([string]$Text) { Write-Host ''; Write-Host "==> $Text" -ForegroundColor Cyan }
function Stop-Setup([string]$Text) { Write-Host $Text -ForegroundColor Red; exit 1 }

Write-Step 'Checking Docker'
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Stop-Setup ("Docker isn't installed. Install Rancher Desktop (https://rancherdesktop.io/) or Docker Desktop, " +
                'start it, and run this again.')
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Stop-Setup 'Docker is installed but not running. Start Rancher Desktop or Docker Desktop, wait until it is ready, and run this again.'
}
docker compose version *> $null
if ($LASTEXITCODE -ne 0) { Stop-Setup 'This needs Docker Compose v2 (docker compose).' }
Write-Host 'Docker is running.'

if (-not $SkipChrome) {
    Write-Step 'Job Agent Chrome'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'install-chrome-launcher.ps1') -Launch
    if ($LASTEXITCODE -ne 0) { Stop-Setup 'Could not set up Job Agent Chrome (see above).' }
}

Write-Step 'Your data folder'
# Create data\ here before Docker starts: a folder Docker creates for the mount belongs to root inside the
# container, and the app (which runs as its own user) can't write to it. An empty one Docker already made is
# replaced; a folder with anything in it is never touched.
if ((Test-Path 'data') -and -not (Get-ChildItem -Force 'data' | Select-Object -First 1)) { Remove-Item 'data' }
New-Item -ItemType Directory -Force 'data' | Out-Null
Write-Host "Data is kept in $(Join-Path (Get-Location) 'data')"

Write-Step 'Building the image (the first build downloads about 1 GB and takes a few minutes)'
docker compose build
if ($LASTEXITCODE -ne 0) { Stop-Setup 'The build failed (see above).' }

if (-not (Test-Path (Join-Path 'data\users' (Join-Path $UserId 'preferences.yaml')))) {
    Write-Step "Creating your user ($UserId)"
    docker compose run --rm agent jobagent init
    if ($LASTEXITCODE -ne 0) { Stop-Setup 'Could not create your user (see above).' }
} else {
    Write-Step "Your user ($UserId) already exists: kept as it is"
}

Write-Step 'Starting the container'
docker compose up -d
if ($LASTEXITCODE -ne 0) { Stop-Setup 'Could not start the container (see above).' }
$status = ''
foreach ($i in 1..45) {
    $status = (docker inspect --format '{{.State.Health.Status}}' job-apply-agent 2> $null | Out-String).Trim()
    if ($status -eq 'healthy') { break }
    Start-Sleep -Seconds 2
}
if ($status -ne 'healthy') { Stop-Setup "The container isn't healthy yet ($status). See: docker compose logs agent" }
Write-Host 'The web app is up.'

Write-Step 'Checking the container can reach Job Agent Chrome'
docker compose exec -T agent jobagent browser check
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Not reachable yet: open "Job Agent Chrome" from the desktop, then run:' -ForegroundColor Yellow
    Write-Host '  docker compose exec agent jobagent browser check' -ForegroundColor Yellow
}

Write-Step 'Done'
Write-Host "Open $Url, then:"
Write-Host '  1. Settings > AI models: choose your models, then add an account: paste its API key, Test, Save.'
Write-Host '  2. Profile > Resume: add your resume and approve the profile.'
Write-Host '  3. Profile > Job targets: add the titles and places you want.'
Write-Host '  4. Settings: check the daily limits.'
if (-not $NoOpen) { Start-Process $Url }
