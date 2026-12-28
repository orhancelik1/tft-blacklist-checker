# Builds standalone Windows desktop app (dist\PoE2-TFT-Overlay\PoE2-TFT-Overlay.exe)
# and portable release archive (dist\PoE2-TFT-Overlay-win64.zip).
param(
    [string]$Version = "1.0.0"
)

$ErrorActionPreference = "Stop"
$projDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projDir

$py = Join-Path $projDir ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $py = "python"
}

Write-Host "[1/4] Ensuring RapidOCR PP-OCRv5 ONNX models are cached locally..." -ForegroundColor Cyan
& $py -c "from config import load_config; from ocr import create_ocr_backend; b = create_ocr_backend(load_config('config.json')['ocr']); b.warmup(); print('OCR models ready:', b.name)"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[2/4] Building standalone PoE2-TFT-Overlay.exe with PyInstaller..." -ForegroundColor Cyan
& $py -m PyInstaller --clean --noconfirm "PoE2-TFT-Overlay.spec"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$distApp = Join-Path $projDir "dist\PoE2-TFT-Overlay"
Copy-Item (Join-Path $projDir "config.json") -Destination (Join-Path $distApp "config.json") -Force
Copy-Item (Join-Path $projDir "README.md") -Destination (Join-Path $distApp "README.md") -Force
if (Test-Path (Join-Path $projDir "LICENSE")) {
    Copy-Item (Join-Path $projDir "LICENSE") -Destination (Join-Path $distApp "LICENSE") -Force
}

Write-Host "[3/4] Packaging portable release zip..." -ForegroundColor Cyan
$zipName = "PoE2-TFT-Overlay-v$Version-win64.zip"
$zipPath = Join-Path $projDir "dist\$zipName"
if (Test-Path $zipPath) { Remove-Item $zipPath -Force }
Compress-Archive -Path $distApp -DestinationPath $zipPath -CompressionLevel Optimal

Write-Host "[4/4] Done!" -ForegroundColor Green
Write-Host "  Executable : $distApp\PoE2-TFT-Overlay.exe"
Write-Host "  Release ZIP: $zipPath"
