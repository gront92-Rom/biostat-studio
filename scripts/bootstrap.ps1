# BioStat Studio S9 — Isolated Multi-PC Bootstrap (Windows PowerShell 5.1)
# Creates isolated .venv from requirements.lock without modifying system Python or microscope envs.

param(
    [switch]$IncludeStandaloneBuilder,
    [switch]$SkipSelfTest
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== BioStat Studio Bootstrap ($env:COMPUTERNAME) ==="
$os = [System.Environment]::OSVersion.VersionString
$arch = $env:PROCESSOR_ARCHITECTURE
if ($Root -match "^[A-Za-z]:") {
    $freeGB = [math]::Round((Get-PSDrive ($Root.Substring(0,1))).Free / 1GB, 1)
} else {
    $freeGB = "unknown (UNC)"
}
Write-Host "OS: $os | Arch: $arch | Free disk: $freeGB GB"

$uv = Get-Command uv -ErrorAction SilentlyContinue
$venvPy = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $venvPy)) {
    if ($uv) {
        Write-Host "Creating isolated Python 3.12 .venv via uv..."
        & $uv.Source venv (Join-Path $Root ".venv") --python 3.12
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } else {
        $sysPy = Get-Command py -ErrorAction SilentlyContinue
        if ($sysPy) {
            Write-Host "Creating isolated .venv via py -3..."
            & $sysPy.Source -3 -m venv (Join-Path $Root ".venv")
        } else {
            $sysPy = Get-Command python -ErrorAction SilentlyContinue
            if (-not $sysPy) { throw "Neither 'uv', 'py', nor 'python' found on PATH." }
            Write-Host "Creating isolated .venv via python -m venv..."
            & $sysPy.Source -m venv (Join-Path $Root ".venv")
        }
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
}

$lockFile = Join-Path $Root "requirements.lock"
if ($uv) {
    if (Test-Path $lockFile) {
        Write-Host "Syncing pinned dependencies from requirements.lock..."
        & $uv.Source pip install --python $venvPy -r $lockFile
    } else {
        & $uv.Source pip install --python $venvPy -e "$Root[dev]"
    }
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $uv.Source pip install --python $venvPy --no-deps -e $Root
    if ($IncludeStandaloneBuilder) {
        & $uv.Source pip install --python $venvPy pyinstaller
    }
} else {
    & $venvPy -m pip install -r $lockFile
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $venvPy -m pip install --no-deps -e $Root
    if ($IncludeStandaloneBuilder) {
        & $venvPy -m pip install pyinstaller
    }
}

$rscript = Get-Command Rscript -ErrorAction SilentlyContinue
if ($rscript) {
    Write-Host "Rscript detected: $($rscript.Source)"
} else {
    Write-Host "Rscript NOT detected (optional for S3/S6 R engines). To install: winget install --id RProject.R" -ForegroundColor Yellow
}

if (-not $SkipSelfTest) {
    & (Join-Path $PSScriptRoot "self_test.ps1")
    exit $LASTEXITCODE
}
Write-Host "Bootstrap complete."
