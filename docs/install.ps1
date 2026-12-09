<#
.SYNOPSIS
  Install or update Fealty on Windows with one command:

    powershell -ExecutionPolicy Bypass -c "irm https://oterocrrll.github.io/fealty/install.ps1 | iex"

.DESCRIPTION
  1. Installs uv (https://docs.astral.sh/uv/) if it is missing. uv brings the right Python.
  2. Downloads the latest Fealty release from GitHub into %USERPROFILE%\Fealty (no Git
     needed). Before the first release exists, it takes the main branch.
     Updating keeps your data: .env, data\ and logs\ are never touched.
  3. Installs its dependencies, creates the "Fealty" desktop shortcut and starts it.
     The first time, Fealty opens its Setup page.

  Options (environment variables, set before running):
    FEALTY_INSTALL_DIR      install somewhere else (default: %USERPROFILE%\Fealty)
    FEALTY_INSTALL_REF      tag or branch to install (default: the latest release)
    FEALTY_INSTALL_NO_START set to 1 to skip the desktop shortcut and starting the app
    FEALTY_INSTALL_WAIT     set to 1 by Fealty's "Update" button: wait for Fealty to close
                            instead of refusing, and don't open a new browser tab
#>

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # Invoke-WebRequest is very slow with the progress bar

$repo = "OteroCRRLL/fealty"
$ref = $env:FEALTY_INSTALL_REF
$dir = if ($env:FEALTY_INSTALL_DIR) { $env:FEALTY_INSTALL_DIR } else { Join-Path $HOME "Fealty" }
$noStart = $env:FEALTY_INSTALL_NO_START -eq "1"
$wait = $env:FEALTY_INSTALL_WAIT -eq "1"
$waitSeconds = 90

function Write-Step($text) { Write-Host "`n==> $text" -ForegroundColor Magenta }
# Errors are thrown and shown as one short message at the end. (No "exit": with "| iex" it
# would close the user's PowerShell window.)
function Stop-Install($text) { throw $text }

function Install-Fealty {
Write-Host "Fealty installer. Folder: $dir"

# --- Safety checks ----------------------------------------------------------------------------
if (Test-Path (Join-Path $dir ".git")) {
    Stop-Install "$dir is a Git copy (a developer's folder). Update it with 'git pull' and 'uv sync'."
}
if (Test-Path $dir) {
    $pyproject = Join-Path $dir "pyproject.toml"
    if (-not ((Test-Path $pyproject) -and (Select-String -Path $pyproject -Pattern '^name = "fealty"' -Quiet))) {
        if (Get-ChildItem $dir -Force | Select-Object -First 1) {
            Stop-Install "$dir exists and is not a Fealty folder. Choose another one with FEALTY_INSTALL_DIR."
        }
    }
}
# Updating the copy that is running would fail halfway: its files are in use.
$venv = Join-Path $dir ".venv"
function Get-Running {
    Get-Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith($venv, [StringComparison]::OrdinalIgnoreCase) }
}
if ($wait) {
    Write-Host "Waiting for Fealty to close..."
    $deadline = (Get-Date).AddSeconds($waitSeconds)
    while ((Get-Running) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
}
$running = Get-Running
if ($running) { Stop-Install "Fealty is running. Close its window (called 'Fealty') and run the installer again." }

# --- 1. uv --------------------------------------------------------------------------------------
Write-Step "Checking uv"
$uvBin = Join-Path $HOME ".local\bin"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    if (Test-Path (Join-Path $uvBin "uv.exe")) {
        $env:Path = "$uvBin;$env:Path"
    } else {
        Write-Host "Installing uv (official installer from astral.sh)"
        powershell -NoProfile -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"
        if ($LASTEXITCODE -ne 0) { Stop-Install "uv could not be installed." }
        $env:Path = "$uvBin;$env:Path"
    }
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Stop-Install "uv was installed but can't be found. Open a new window and try again." }
Write-Host (uv --version)

# --- 2. Which version -----------------------------------------------------------------------
if (-not $ref) {
    try {
        $release = Invoke-RestMethod -Uri "https://api.github.com/repos/$repo/releases/latest" `
            -Headers @{ "User-Agent" = "fealty-installer"; "Accept" = "application/vnd.github+json" }
        $ref = $release.tag_name
    } catch {
        # Never fall back to unreleased code: that's what a busy GitHub (rate limit) would cause.
        Stop-Install "Couldn't ask GitHub for the latest version (no internet, or GitHub is busy). Try again in a few minutes."
    }
}

# --- 3. Download --------------------------------------------------------------------------------
Write-Step "Downloading Fealty ($ref)"
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("fealty-install-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $tmp | Out-Null
try {
    $zip = Join-Path $tmp "fealty.zip"
    # A release has the code attached as fealty.zip: GitHub counts those downloads (just a number,
    # nothing about who). Older releases and branches: GitHub's own source ZIP.
    try {
        Invoke-WebRequest -Uri "https://github.com/$repo/releases/download/$ref/fealty.zip" -OutFile $zip -UseBasicParsing
    } catch {
        # Only when there's no fealty.zip (a branch, or a release older than 0.3): any other
        # error stops, because GitHub's source ZIP lacks the one-click Google login.
        $status = 0
        if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
        if ($status -ne 404) { Stop-Install "The download failed. Check your connection and try again." }
        Invoke-WebRequest -Uri "https://github.com/$repo/archive/$ref.zip" -OutFile $zip -UseBasicParsing
    }
    Expand-Archive -Path $zip -DestinationPath $tmp
    $source = Get-ChildItem $tmp -Directory | Select-Object -First 1
    if (-not (Test-Path (Join-Path $source.FullName "pyproject.toml"))) { Stop-Install "The download looks wrong." }

    New-Item -ItemType Directory -Force $dir | Out-Null
    # Mirror the code, but never touch the user's own files. A download without Fealty's shared
    # Google client (a branch) keeps the one already installed.
    $keep = @(".env")
    if (-not (Test-Path (Join-Path $source.FullName "shared-client.toml"))) { $keep += "shared-client.toml" }
    robocopy $source.FullName $dir /MIR /NFL /NDL /NJH /NJS /NP /XD data logs .venv /XF @keep | Out-Null
    if ($LASTEXITCODE -ge 8) { Stop-Install "Copying the files failed (robocopy code $LASTEXITCODE)." }
    $global:LASTEXITCODE = 0
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}

# --- 4. Dependencies ----------------------------------------------------------------------------
Write-Step "Installing Python and dependencies (the first time takes a minute)"
Push-Location $dir
try {
    uv sync --frozen --no-dev
    if ($LASTEXITCODE -ne 0) { Stop-Install "uv sync failed." }
} finally {
    Pop-Location
}

# --- Port ---------------------------------------------------------------------------------------
# Fealty uses port 8000 unless .env says otherwise. If another program already has it and this copy
# isn't connected to Google yet (Google's login is tied to the port), pick a free port and save it
# in .env, before the Setup page shows the address to give Google.
$envFile = Join-Path $dir ".env"
$envText = if (Test-Path $envFile) { Get-Content $envFile -Raw } else { "" }
$port = 8000
if ($envText -match '(?m)^\s*FEALTY_SERVER__PORT\s*=\s*"?(\d+)') {
    $port = [int]$Matches[1]
} elseif ($envText -notmatch '(?m)^\s*FEALTY_GOOGLE__CLIENT_ID\s*=\s*\S') {
    function Test-PortTaken($p) {
        $null -ne (Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue)
    }
    if (Test-PortTaken $port) {
        $free = $port + 1
        while ($free -lt $port + 100 -and (Test-PortTaken $free)) { $free++ }
        Write-Step "Port $port is used by another program: Fealty will use port $free"
        $line = "FEALTY_SERVER__PORT=$free"
        if ($envText -and -not $envText.EndsWith("`n")) { $line = "`n$line" }
        [IO.File]::AppendAllText($envFile, "$line`n")
        $port = $free
    }
}

# --- 5. Shortcut and start ----------------------------------------------------------------------
if ($noStart) {
    Write-Host "`nFealty is installed in $dir." -ForegroundColor Green
    return
}
Write-Step "Creating the desktop shortcut and starting Fealty"
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $dir "scripts\install-shortcut.ps1")
$startArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $dir "scripts\start-fealty.ps1"))
if ($wait) { $startArgs += "-NoBrowser" }  # the "Updating" page is already open and reloads itself
powershell @startArgs

Write-Host @"

Fealty is installed in $dir and running at http://127.0.0.1:$port
- Next: follow the Setup page that just opened (about 15 minutes, once).
- Next time, use the "Fealty" shortcut on your desktop.
- To update, run the same command again: your data is kept.
"@ -ForegroundColor Green
}

try {
    Install-Fealty
} catch {
    Write-Host "`n$($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Fealty was not installed. Nothing of yours was deleted." -ForegroundColor Red
    if ($wait) { Read-Host "Press Enter to close this window" }  # opened by the Update button
}
