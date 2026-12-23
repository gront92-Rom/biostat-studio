# BioStat Studio S9 — Engine Self-Test & Build Manifest Generator (PowerShell 5.1)
param(
    [ValidateSet("developer", "standalone")]
    [string]$Edition = "developer"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    throw "Isolated .venv missing at $venvPy. Run scripts\bootstrap.ps1 first."
}

$env:QT_QPA_PLATFORM = "offscreen"
if (Test-Path "C:\Windows\Fonts") {
    $env:QT_QPA_FONTDIR = "C:\Windows\Fonts"
}

Write-Host "=== Running BioStat Studio self-test on $env:COMPUTERNAME ==="
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$pytestOut = & $venvPy -m pytest (Join-Path $Root "tests") -q 2>&1
$pytestCode = $LASTEXITCODE
$ErrorActionPreference = $prevEap
$pytestText = ($pytestOut | Out-String).Trim()
Write-Host $pytestText

$manifestJson = & $venvPy -c @"
import hashlib, importlib.metadata as m, json, platform, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path
from biostat_studio import __version__
from biostat_studio.core.config import detect_runtime

root = Path(r'$Root')
rt = detect_runtime()
pkgs = {}
for p in ['PySide6','numpy','scipy','pandas','statsmodels','scikit-learn','pingouin','matplotlib','seaborn','openpyxl','pytest']:
    try:
        pkgs[p] = m.version(p)
    except m.PackageNotFoundError:
        pkgs[p] = None

# Deterministic source tree hash
h = hashlib.sha256()
for fp in sorted((root / 'src').rglob('*')):
    if fp.is_file() and fp.suffix in ('.py', '.R'):
        h.update(fp.relative_to(root).as_posix().encode())
        h.update(fp.read_bytes())

git_sha = None
if (root / '.git').exists():
    try:
        git_sha = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], cwd=root, text=True).strip()
    except Exception:
        git_sha = None

manifest = {
    'app_name': 'BioStat Studio',
    'version': __version__,
    'edition': '$Edition',
    'machine_name': platform.node(),
    'os': platform.platform(),
    'architecture': platform.machine(),
    'timestamp_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    'git_commit': git_sha,
    'source_sha256': h.hexdigest(),
    'python_version': rt.python_version,
    'rscript_exe': rt.rscript_exe,
    'r_status': 'available' if rt.rscript_exe else 'not_installed',
    'prism_exe': rt.prism_exe,
    'prism_version': rt.prism_version,
    'packages': pkgs,
    'self_test_exit_code': $pytestCode,
    'self_test_status': 'PASS' if $pytestCode == 0 else 'FAIL',
}
out = root / 'build_manifest.json'
out.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
print(f'MANIFEST_WRITTEN={out}')
"@
$manifestCode = $LASTEXITCODE
Write-Host $manifestJson
if ($pytestCode -ne 0) { exit $pytestCode }
if ($manifestCode -ne 0) { exit $manifestCode }
