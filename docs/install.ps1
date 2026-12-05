<#
.SYNOPSIS
  Install or update Fealty on Windows with one command:

    powershell -ExecutionPolicy Bypass -c "irm https://oterocrrll.github.io/fealty/install.ps1 | iex"

.DESCRIPTION
  1. Installs uv (https://docs.astral.sh/uv/) if it is missing. uv brings the right Python.
  2. Downloads the latest Fealty from GitHub into %USERPROFILE%\Fealty (no Git needed).
     Updating keeps your data: .env, data\ and logs\ are never touched.
  3. Installs its dependencies, creates the "Fealty" desktop shortcut and starts it.
     The first time, Fealty opens its Setup page.

  Options (environment variables, set before running):
    FEALTY_INSTALL_DIR      install somewhere else (default: %USERPROFILE%\Fealty)
    FEALTY_INSTALL_REF      branch or tag to install (default: main)
    FEALTY_INSTALL_NO_START set to 1 to skip the desktop shortcut and starting the app
#>

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # Invoke-WebRequest is very slow with the progress bar

$repo = "OteroCRRLL/fealty"
$ref = if ($env:FEALTY_INSTALL_REF) { $env:FEALTY_INSTALL_REF } else { "main" }
$dir = if ($env:FEALTY_INSTALL_DIR) { $env:FEALTY_INSTALL_DIR } else { Join-Path $HOME "Fealty" }
$noStart = $env:FEALTY_INSTALL_NO_START -eq "1"

function Write-Step($text) { Write-Host "`n==> $text" -ForegroundColor Magenta }
# Errors are thrown and shown as one short message at the end. (No "exit": with "| iex" it
# would close the user's PowerShell window.)
function Stop-Install($text) { throw $text }

function Install-Fealty {
Write-Host "Fealty installer. Folder: $dir"

# --- Safety checks ----------------------------------------------------------------------------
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
$running = Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($venv, [StringComparison]::OrdinalIgnoreCase) }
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

# --- 2. Download --------------------------------------------------------------------------------
Write-Step "Downloading Fealty ($ref)"
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("fealty-install-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory $tmp | Out-Null
try {
    $zip = Join-Path $tmp "fealty.zip"
    Invoke-WebRequest -Uri "https://github.com/$repo/archive/$ref.zip" -OutFile $zip -UseBasicParsing
    Expand-Archive -Path $zip -DestinationPath $tmp
    $source = Get-ChildItem $tmp -Directory | Select-Object -First 1
    if (-not (Test-Path (Join-Path $source.FullName "pyproject.toml"))) { Stop-Install "The download looks wrong." }

    New-Item -ItemType Directory -Force $dir | Out-Null
    # Mirror the code, but never touch the user's own files.
    robocopy $source.FullName $dir /MIR /NFL /NDL /NJH /NJS /NP /XD data logs .venv /XF .env | Out-Null
    if ($LASTEXITCODE -ge 8) { Stop-Install "Copying the files failed (robocopy code $LASTEXITCODE)." }
    $global:LASTEXITCODE = 0
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}

# --- 3. Dependencies ----------------------------------------------------------------------------
Write-Step "Installing Python and dependencies (the first time takes a minute)"
Push-Location $dir
try {
    uv sync --frozen --no-dev
    if ($LASTEXITCODE -ne 0) { Stop-Install "uv sync failed." }
} finally {
    Pop-Location
}

# --- 4. Shortcut and start ----------------------------------------------------------------------
if ($noStart) {
    Write-Host "`nFealty is installed in $dir." -ForegroundColor Green
    return
}
Write-Step "Creating the desktop shortcut and starting Fealty"
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $dir "scripts\install-shortcut.ps1")
powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $dir "scripts\start-fealty.ps1")

Write-Host @"

Fealty is installed in $dir and running at http://127.0.0.1:8000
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
}
