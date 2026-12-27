# BioStat Studio S9 — Multi-PC Build Script (Developer or Standalone Edition)
param(
    [ValidateSet("Developer", "Standalone")]
    [string]$Edition = "Developer",
    [switch]$SkipSelfTest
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
    if (-not $SkipSelfTest) {
        & (Join-Path $PSScriptRoot "self_test.ps1") -Edition "developer"
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    Write-Host "Developer Edition ready: launch via run_biostat.bat"
    exit 0
}

Write-Host "=== Building Standalone Edition (Slim PyInstaller onedir) ==="
$hasPyI = & $venvPy -c "import importlib.util; print(int(bool(importlib.util.find_spec('PyInstaller'))))"
if ($hasPyI.Trim() -ne "1") {
    Write-Host "PyInstaller not installed in .venv. Run: .\scripts\bootstrap.ps1 -IncludeStandaloneBuilder" -ForegroundColor Yellow
    exit 2
}

$distDir = Join-Path $Root "dist"
$buildDir = Join-Path $Root "build"
$entry = Join-Path $Root "src\biostat_studio\__main__.py"
$rScripts = Join-Path $Root "src\biostat_studio\workers\r_scripts"
$pyWorker = Join-Path $Root "src\biostat_studio\workers\python_worker_cli.py"
$rDataArg = "$rScripts;biostat_studio/workers/r_scripts"
$wDataArg = "$pyWorker;biostat_studio/workers"

& $venvPy -m PyInstaller --noconfirm --clean --onedir --windowed --name "BioStatStudio" `
    --hidden-import biostat_studio.workers.python_worker_cli `
    --hidden-import pingouin --hidden-import statsmodels.formula.api `
    --hidden-import scipy.special._ufuncs_cxx `
    --exclude-module PySide6.QtWebEngineCore --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.QtWebEngineQuick `
    --exclude-module PySide6.QtPdf --exclude-module PySide6.QtPdfWidgets `
    --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQuickWidgets `
    --exclude-module PySide6.Qt3DCore --exclude-module PySide6.Qt3DRender `
    --exclude-module PySide6.QtMultimedia --exclude-module PySide6.QtBluetooth --exclude-module PySide6.QtDesigner `
    --exclude-module pytest --exclude-module tkinter --exclude-module IPython `
    --add-data $rDataArg --add-data $wDataArg --distpath $distDir --workpath $buildDir $entry
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$appOut = Join-Path $distDir "BioStatStudio"
foreach ($doc in @("README.md", "STUDENT_GUIDE_RU.md", "LICENSE")) {
    $srcDoc = Join-Path $Root $doc
    if (Test-Path $srcDoc) { Copy-Item $srcDoc $appOut -Force }
}

Write-Host "=== Running frozen BioStatStudio.exe --smoke-test ==="
$exePath = Join-Path $appOut "BioStatStudio.exe"
$smokeProc = Start-Process -FilePath $exePath -ArgumentList "--smoke-test" -Wait -PassThru -NoNewWindow
if ($smokeProc.ExitCode -ne 0) {
    throw "Frozen BioStatStudio.exe --smoke-test FAILED with exit code $($smokeProc.ExitCode)"
}
Write-Host "Frozen smoke test PASSED (exit 0)." -ForegroundColor Green

if (-not $SkipSelfTest) {
    & (Join-Path $PSScriptRoot "self_test.ps1") -Edition "standalone"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
Write-Host "Standalone Edition built at: $exePath"
