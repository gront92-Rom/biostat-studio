# BioStat Studio S9 — Safe Atomic Update with Automatic Rollback
# NEVER touches user SQLite DB / immutable raw snapshots (~/.biostat_studio/).
param(
    [string]$Remote = "origin",
    [string]$Branch = "main"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$backupRoot = Join-Path $Root "backups\src_$ts"
New-Item -ItemType Directory -Force -Path $backupRoot | Out-Null

Write-Host "Backing up current app code to $backupRoot (user DB untouched)..."
Copy-Item -Recurse -Force (Join-Path $Root "src") (Join-Path $backupRoot "src")
Copy-Item -Recurse -Force (Join-Path $Root "scripts") (Join-Path $backupRoot "scripts")
Copy-Item -Recurse -Force (Join-Path $Root "tests") (Join-Path $backupRoot "tests")
Copy-Item -Force (Join-Path $Root "pyproject.toml"), (Join-Path $Root "requirements.lock") $backupRoot
if (Test-Path (Join-Path $Root "build_manifest.json")) {
    Copy-Item -Force (Join-Path $Root "build_manifest.json") $backupRoot
}

if (Test-Path (Join-Path $Root ".git")) {
    $hasRemote = (git remote) -contains $Remote
    if ($hasRemote) {
        $dirty = git status --porcelain
        if ($dirty) {
            throw "Working tree has uncommitted changes — commit or stash before running update.ps1."
        }
        Write-Host "Pulling $Remote/$Branch..."
        git pull --ff-only $Remote $Branch
        if ($LASTEXITCODE -ne 0) {
            Write-Host "Git pull failed; rolling back." -ForegroundColor Red
            & (Join-Path $PSScriptRoot "rollback.ps1") -BackupName "src_$ts"
            exit 1
        }
    } else {
        Write-Host "No git remote '$Remote' configured — validating local tree only."
    }
}

Write-Host "Syncing environment & running self-test..."
& (Join-Path $PSScriptRoot "bootstrap.ps1")
if ($LASTEXITCODE -ne 0) {
    Write-Host "Self-test FAILED after update — rolling back automatically!" -ForegroundColor Red
    & (Join-Path $PSScriptRoot "rollback.ps1") -BackupName "src_$ts"
    exit 1
}
Write-Host "Update verified and complete. User data in ~/.biostat_studio was untouched."
