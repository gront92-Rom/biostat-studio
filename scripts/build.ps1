# BioStat Studio S9 — Multi-PC Build Script (Developer or Standalone Edition)
param(
    [ValidateSet("Developer", "Standalone")]
    [string]$Edition = "Developer"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    throw "Isolated .venv missing. Run scripts\bootstrap.ps1 first."
}

if ($Edition -eq "Developer") {
    Write-Host "=== Building Developer Edition ==="
    & (Join-Path $PSScriptRoot "self_test.ps1") -Edition "developer"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Host "Developer Edition ready: launch via run_biostat.bat"
    exit 0
}

Write-Host "=== Building Standalone Edition (PyInstaller onedir) ==="
$hasPyI = & $venvPy -c "import importlib.util; print(int(bool(importlib.util.find_spec('PyInstaller'))))"
if ($hasPyI.Trim() -ne "1") {
    Write-Host "PyInstaller not installed in .venv. Run: .\scripts\bootstrap.ps1 -IncludeStandaloneBuilder" -ForegroundColor Yellow
    exit 2
}

$distDir = Join-Path $Root "dist"
$buildDir = Join-Path $Root "build"
$entry = Join-Path $Root "src\biostat_studio\__main__.py"
$rScripts = Join-Path $Root "src\biostat_studio\workers\r_scripts"
$dataArg = "$rScripts;biostat_studio/workers/r_scripts"

& $venvPy -m PyInstaller --noconfirm --clean --onedir --windowed --name "BioStatStudio" `
    --hidden-import biostat_studio.workers.python_worker_cli `
    --hidden-import pingouin --hidden-import statsmodels.formula.api `
    --add-data $dataArg --distpath $distDir --workpath $buildDir $entry
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& (Join-Path $PSScriptRoot "self_test.ps1") -Edition "standalone"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Standalone Edition built at: $distDir\BioStatStudio\BioStatStudio.exe"
