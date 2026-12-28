# Creates a Desktop shortcut ("TFT Blacklist Checker.lnk") pointing to the standalone .exe
# if built, or falling back to pythonw.exe + TFT Blacklist Checker.pyw.
$ErrorActionPreference = "Stop"
$projDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$exePath = Join-Path $projDir "dist\TFT-Blacklist-Checker\TFT-Blacklist-Checker.exe"
$pyw = Join-Path $projDir ".venv\Scripts\pythonw.exe"
$entry = Join-Path $projDir "TFT Blacklist Checker.pyw"
$icon = Join-Path $projDir "assets\app_icon.ico"
$desktop = [Environment]::GetFolderPath("Desktop")

# Remove legacy shortcut name if present
$oldLnk = Join-Path $desktop "PoE2 TFT Overlay.lnk"
if (Test-Path $oldLnk) {
    Remove-Item $oldLnk -Force
    Write-Output "Removed old shortcut: $oldLnk"
}

$lnkPath = Join-Path $desktop "TFT Blacklist Checker.lnk"
$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($lnkPath)
$shortcut.Description = "TFT Blacklist Checker Desktop Overlay for Path of Exile 2"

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
Write-Output "Desktop shortcut created: $lnkPath"
