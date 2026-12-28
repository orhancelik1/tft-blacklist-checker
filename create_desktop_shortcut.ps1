# Creates a Desktop shortcut ("PoE2 TFT Overlay.lnk") pointing to the standalone .exe
# if built, or falling back to pythonw.exe + PoE2 TFT Overlay.pyw.
$ErrorActionPreference = "Stop"
$projDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$exePath = Join-Path $projDir "dist\PoE2-TFT-Overlay\PoE2-TFT-Overlay.exe"
$pyw = Join-Path $projDir ".venv\Scripts\pythonw.exe"
$entry = Join-Path $projDir "PoE2 TFT Overlay.pyw"
$icon = Join-Path $projDir "assets\app_icon.ico"
$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop "PoE2 TFT Overlay.lnk"

$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($lnkPath)
$shortcut.Description = "Path of Exile 2 TFT Public Blacklist Desktop Overlay"

if (Test-Path $exePath) {
    $shortcut.TargetPath = $exePath
    $shortcut.Arguments = ""
    $shortcut.WorkingDirectory = Split-Path -Parent $exePath
    $shortcut.IconLocation = $exePath
    Write-Output "Targeting standalone executable: $exePath"
} elseif (Test-Path $pyw) {
    $shortcut.TargetPath = $pyw
    $shortcut.Arguments = "`"$entry`""
    $shortcut.WorkingDirectory = $projDir
    if (Test-Path $icon) {
        $shortcut.IconLocation = $icon
    }
    Write-Output "Targeting pythonw launcher: $entry"
} else {
    throw "Neither standalone .exe nor .venv pythonw.exe was found."
}

$shortcut.Save()
Write-Output "Desktop shortcut updated: $lnkPath"
