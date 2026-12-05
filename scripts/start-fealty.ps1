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

function Show-Problem($text) {
    if ($NoBrowser) { Write-Error $text; exit 1 }
    Add-Type -AssemblyName PresentationFramework
    [System.Windows.MessageBox]::Show($text, "Fealty") | Out-Null
    exit 1
}

# True only if Fealty itself answers (another program may use the same port).
function Test-Fealty {
    try {
        $response = Invoke-WebRequest -Uri "$url/health" -UseBasicParsing -TimeoutSec 2
        $health = $response.Content | ConvertFrom-Json
        # "app" since 0.3.1; db_revision for older copies.
        return ($health.app -eq "fealty") -or ($null -ne $health.db_revision)
    } catch {
        return $false
    }
}

# Something else is listening on the port (on any address).
function Test-PortTaken {
    $listening = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    return $null -ne $listening
}

if (-not (Test-Fealty)) {
    if (Test-PortTaken) {
        # Suggest the first free port after it.
        $next = $port + 1
        while ($next -lt $port + 100 -and (Get-NetTCPConnection -LocalPort $next -State Listen -ErrorAction SilentlyContinue)) { $next++ }
        Show-Problem (@(
            "Another program is using port $port, so Fealty can't start there.",
            "",
            "To use another port, add this line to $root\.env (create the file if it doesn't exist):",
            "FEALTY_SERVER__PORT=$next",
            "",
            "If you already connected Google, also add http://127.0.0.1:$next/auth/callback to your OAuth",
            "client's Authorized redirect URIs in Google Cloud (Fealty's Setup page shows it)."
        ) -join "`n")
    }
    $exe = Join-Path $root ".venv\Scripts\fealty.exe"
    if (-not (Test-Path $exe)) {
        Show-Problem "Fealty is not installed in $root (missing .venv). Run 'uv sync' there first."
    }
    # The console window shows the app's log; it starts minimized. Closing it stops Fealty.
    Start-Process -FilePath "cmd.exe" -ArgumentList "/c", "title Fealty && `"$exe`"" -WorkingDirectory $root -WindowStyle Minimized
    $deadline = (Get-Date).AddSeconds($StartupTimeoutSeconds)
    while (-not (Test-Fealty)) {
        if ((Get-Date) -gt $deadline) {
            Show-Problem "Fealty did not start within $StartupTimeoutSeconds seconds. See $root\logs\fealty.log"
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
