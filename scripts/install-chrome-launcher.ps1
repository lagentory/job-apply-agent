<#
.SYNOPSIS
  Creates "Job Agent Chrome": your installed Chrome with its own profile and a debug port on this PC only, which the
  Job Agent container drives (tech-design 18; user guide docs/workflow/04-user-guide-docker.md).

.DESCRIPTION
  - Finds chrome.exe (no download, nothing installed).
  - Uses a separate profile at %LOCALAPPDATA%\JobAgent\chrome-profile: your everyday Chrome, its tabs and sign-ins
    are untouched. You sign in to LinkedIn there once, by hand.
  - Adds "Job Agent Chrome" shortcuts to the Desktop and to Startup (so it is open when the daily run starts).
  - Chrome listens on 127.0.0.1 only. Docker (Rancher Desktop, Docker Desktop) reaches it through
    host.docker.internal. Anything else running on this PC can reach that port too, so only use this profile for
    Job Agent and close it when you don't want it driven.

.PARAMETER Port      Debug port (default 9222; set JOBAGENT_CDP_URL in .env if you change it).
.PARAMETER NoStartup Don't start it when you sign in to Windows.
.PARAMETER Launch    Start it now and check the port answers.
.PARAMETER Uninstall Remove the shortcuts (the profile stays unless -RemoveProfile).
.PARAMETER RemoveProfile With -Uninstall: also delete the profile (signs you out of LinkedIn there).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install-chrome-launcher.ps1 -Launch
#>
[CmdletBinding()]
param(
    [int]$Port = 9222,
    [switch]$NoStartup,
    [switch]$Launch,
    [switch]$Uninstall,
    [switch]$RemoveProfile
)

$ErrorActionPreference = 'Stop'
$Name = 'Job Agent Chrome'
$ProfileDir = Join-Path $env:LOCALAPPDATA 'JobAgent\chrome-profile'
$Desktop = [Environment]::GetFolderPath('Desktop')
$Startup = [Environment]::GetFolderPath('Startup')
$Links = @((Join-Path $Desktop "$Name.lnk"), (Join-Path $Startup "$Name.lnk"))

if ($Uninstall) {
    foreach ($l in $Links) { if (Test-Path $l) { Remove-Item $l; Write-Host "Removed $l" } }
    if ($RemoveProfile -and (Test-Path $ProfileDir)) {
        Remove-Item -Recurse -Force $ProfileDir
        Write-Host "Removed the profile $ProfileDir"
    } else {
        Write-Host "Kept the profile $ProfileDir (add -RemoveProfile to delete it)."
    }
    return
}

function Find-Chrome {
    $candidates = @(
        (Join-Path $env:ProgramFiles 'Google\Chrome\Application\chrome.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Google\Chrome\Application\chrome.exe'),
        (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe')
    )
    foreach ($key in @('HKLM:', 'HKCU:')) {
        $p = Join-Path $key 'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe'
        if (Test-Path $p) { $candidates += (Get-ItemProperty $p).'(default)' }
    }
    foreach ($c in $candidates) { if ($c -and (Test-Path $c)) { return $c } }
    throw 'Google Chrome was not found. Install it from https://www.google.com/chrome/ and run this again.'
}

$Chrome = Find-Chrome
New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null
$ChromeArgs = "--remote-debugging-port=$Port --remote-debugging-address=127.0.0.1 --user-data-dir=`"$ProfileDir`" " +
              '--no-first-run --no-default-browser-check https://www.linkedin.com/feed/'

$shell = New-Object -ComObject WScript.Shell
$targets = if ($NoStartup) { @($Links[0]) } else { $Links }
if ($NoStartup -and (Test-Path $Links[1])) { Remove-Item $Links[1] }
foreach ($l in $targets) {
    $s = $shell.CreateShortcut($l)
    $s.TargetPath = $Chrome
    $s.Arguments = $ChromeArgs
    $s.WorkingDirectory = Split-Path $Chrome
    $s.IconLocation = "$Chrome,0"
    $s.Description = 'Chrome with its own profile, driven by Job Agent (debug port on this PC only)'
    $s.Save()
    Write-Host "Created $l"
}
Write-Host "Chrome:  $Chrome"
Write-Host "Profile: $ProfileDir"
Write-Host "Port:    127.0.0.1:$Port"

if ($Launch) {
    Start-Process -FilePath $Chrome -ArgumentList $ChromeArgs
    $ok = $false
    foreach ($i in 1..20) {
        Start-Sleep -Milliseconds 500
        try {
            $v = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/json/version" -TimeoutSec 2
            Write-Host "Job Agent Chrome is up: $($v.Browser)"
            $ok = $true
            break
        } catch { }
    }
    if (-not $ok) {
        Write-Warning ("No answer on port $Port. If a Job Agent Chrome window was already open without the port, " +
                       'close it and use the new shortcut.')
    }
}
Write-Host ''
Write-Host 'Next: sign in to LinkedIn in that window (by hand, once), then: docker compose up -d'
