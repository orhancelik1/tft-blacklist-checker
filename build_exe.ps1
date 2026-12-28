# Builds ultra-slim TFT-Blacklist-Checker.exe + Inno Setup installer (Setup.exe) + SHA256SUMS.txt
param(
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"
$projDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projDir

$py = Join-Path $projDir ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $py = "python"
}

if (-not $Version) {
    $Version = (& $py -c "from version import __version__; print(__version__)").Trim()
}

Write-Host "[1/4] Building ultra-slim TFT-Blacklist-Checker.exe (Zero OpenCV)..." -ForegroundColor Cyan
& $py -m PyInstaller --clean --noconfirm "TFT-Blacklist-Checker.spec"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$distApp = Join-Path $projDir "dist\TFT-Blacklist-Checker"
Copy-Item (Join-Path $projDir "config.json") -Destination (Join-Path $distApp "config.json") -Force
Copy-Item (Join-Path $projDir "README.md") -Destination (Join-Path $distApp "README.md") -Force
if (Test-Path (Join-Path $projDir "LICENSE")) {
    Copy-Item (Join-Path $projDir "LICENSE") -Destination (Join-Path $distApp "LICENSE") -Force
}

Write-Host "[2/4] Locating Inno Setup 6 compiler (ISCC.exe)..." -ForegroundColor Cyan
$iscc = $null
$cmd = Get-Command iscc -ErrorAction SilentlyContinue
if ($cmd) { $iscc = $cmd.Source }
if (-not $iscc) {
    foreach ($candidate in @(
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )) {
        if (Test-Path $candidate) {
            $iscc = $candidate
            break
        }
    }
}
if (-not $iscc) {
    throw "Inno Setup 6 (ISCC.exe) not found! Install via: winget install JRSoftware.InnoSetup"
}

Write-Host "[3/4] Compiling single-file Windows Installer (LZMA2 Ultra)..." -ForegroundColor Cyan
& $iscc "/DMyAppVersion=$Version" "installer.iss"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$setupExe = Join-Path $projDir "dist\TFT-Blacklist-Checker-Setup-v$Version.exe"
if (-not (Test-Path $setupExe)) {
    throw "Expected installer not found: $setupExe"
}

Write-Host "[4/4] Generating SHA256SUMS.txt..." -ForegroundColor Cyan
$hash = (Get-FileHash -Path $setupExe -Algorithm SHA256).Hash.ToLower()
$setupName = Split-Path -Leaf $setupExe
$shaFile = Join-Path $projDir "dist\SHA256SUMS.txt"
"$hash  $setupName" | Set-Content -Path $shaFile -Encoding ascii

$sizeMB = [math]::Round((Get-Item $setupExe).Length / 1MB, 1)
Write-Host ""
Write-Host "Build complete!" -ForegroundColor Green
Write-Host "  Installer  : $setupExe ($sizeMB MB)"
Write-Host "  SHA-256    : $shaFile"
