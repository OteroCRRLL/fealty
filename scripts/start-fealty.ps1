<#
.SYNOPSIS
  Start Fealty (if it isn't running yet) and open it in Brave.

.DESCRIPTION
  Used by the desktop shortcut (see install-shortcut.ps1). The app runs in a minimized
  console window called "Fealty": close that window to stop the app.
  Brave is used if installed, otherwise the default browser.

.PARAMETER NoBrowser
  Start the app and wait until it answers, but don't open a browser (for testing).
#>
param(
    [switch]$NoBrowser,
    [int]$StartupTimeoutSeconds = 60
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

# Host and port come from config.toml ([server] section), like the app itself.
$serverHost = "127.0.0.1"
$port = 8000
$config = Join-Path $root "config.toml"
if (Test-Path $config) {
    $section = ""
    foreach ($line in Get-Content $config) {
        if ($line -match '^\s*\[(.+)\]') { $section = $Matches[1].Trim() }
        elseif ($section -eq "server" -and $line -match '^\s*port\s*=\s*(\d+)') { $port = [int]$Matches[1] }
        elseif ($section -eq "server" -and $line -match '^\s*host\s*=\s*"([^"]+)"') { $serverHost = $Matches[1] }
    }
}
# .env wins over config.toml, like in the app (and it survives updates: config.toml doesn't).
$envFile = Join-Path $root ".env"
if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
        if ($line -match '^\s*FEALTY_SERVER__PORT\s*=\s*"?(\d+)"?\s*$') { $port = [int]$Matches[1] }
        elseif ($line -match '^\s*FEALTY_SERVER__HOST\s*=\s*"?([^"\s]+)"?\s*$') { $serverHost = $Matches[1] }
    }
}
$url = "http://${serverHost}:${port}"

function Test-Fealty {
    try {
        $response = Invoke-WebRequest -Uri "$url/health" -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

if (-not (Test-Fealty)) {
    $exe = Join-Path $root ".venv\Scripts\fealty.exe"
    if (-not (Test-Path $exe)) {
        Add-Type -AssemblyName PresentationFramework
        [System.Windows.MessageBox]::Show("Fealty is not installed in $root (missing .venv). Run 'uv sync' there first.", "Fealty") | Out-Null
        exit 1
    }
    # The console window shows the app's log; it starts minimized. Closing it stops Fealty.
    Start-Process -FilePath "cmd.exe" -ArgumentList "/c", "title Fealty && `"$exe`"" -WorkingDirectory $root -WindowStyle Minimized
    $deadline = (Get-Date).AddSeconds($StartupTimeoutSeconds)
    while (-not (Test-Fealty)) {
        if ((Get-Date) -gt $deadline) {
            Add-Type -AssemblyName PresentationFramework
            [System.Windows.MessageBox]::Show("Fealty did not start within $StartupTimeoutSeconds seconds. See $root\logs\fealty.log", "Fealty") | Out-Null
            exit 1
        }
        Start-Sleep -Milliseconds 500
    }
}

if ($NoBrowser) {
    Write-Output "Fealty is running at $url"
    exit 0
}

$brave = @(
    "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe",
    "${env:ProgramFiles(x86)}\BraveSoftware\Brave-Browser\Application\brave.exe",
    "$env:LOCALAPPDATA\BraveSoftware\Brave-Browser\Application\brave.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($brave) { Start-Process -FilePath $brave -ArgumentList $url }
else { Start-Process $url }
