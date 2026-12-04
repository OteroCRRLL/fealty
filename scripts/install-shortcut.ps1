<#
.SYNOPSIS
  Create (or update) the "MyTube" shortcut on the desktop.

.DESCRIPTION
  The shortcut runs start-mytube.ps1: it starts the app if needed and opens it in Brave.
  To remove it, just delete the shortcut from the desktop.
#>
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$launcher = Join-Path $PSScriptRoot "start-mytube.ps1"
$desktop = [Environment]::GetFolderPath("Desktop")
$path = Join-Path $desktop "MyTube.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($path)
$shortcut.TargetPath = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
$shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcher`""
$shortcut.WorkingDirectory = $root
$shortcut.WindowStyle = 7  # minimized: no PowerShell window flashing
$shortcut.Description = "Start MyTube and open it in the browser"
$icon = Join-Path $root "src\mytube\web\static\mytube.ico"
if (Test-Path $icon) { $shortcut.IconLocation = $icon }
$shortcut.Save()
Write-Output "Shortcut created: $path"
