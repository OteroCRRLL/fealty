<#
.SYNOPSIS
  Create (or update) the "Fealty" shortcut on the desktop.

.DESCRIPTION
  The shortcut runs start-fealty.ps1: it starts the app if needed and opens it in Brave.
  To remove it, just delete the shortcut from the desktop.
#>
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$launcher = Join-Path $PSScriptRoot "start-fealty.ps1"
$desktop = [Environment]::GetFolderPath("Desktop")
$path = Join-Path $desktop "Fealty.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($path)
$shortcut.TargetPath = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
$shortcut.WorkingDirectory = $root
$shortcut.WindowStyle = 7  # minimized: no PowerShell window flashing
$shortcut.Description = "Start Fealty and open it in the browser"
$icon = Join-Path $root "src\fealty\web\static\fealty.ico"
if (Test-Path $icon) {
  # Windows caches shortcut icons by file path, so a new logo would not show. Point the
  # shortcut at a copy named after the icon's content: a new icon gets a new path.
  $hash = (Get-FileHash $icon -Algorithm SHA256).Hash.Substring(0, 12).ToLower()
  $iconDir = Join-Path $root "data\icons"
  New-Item -ItemType Directory -Force $iconDir | Out-Null
  Get-ChildItem $iconDir -Filter "fealty-*.ico" | Where-Object { $_.Name -ne "fealty-$hash.ico" } | Remove-Item
  $copy = Join-Path $iconDir "fealty-$hash.ico"
  Copy-Item $icon $copy -Force
  $shortcut.IconLocation = "$copy,0"
}
$shortcut.Save()
Write-Output "Shortcut created: $path"
