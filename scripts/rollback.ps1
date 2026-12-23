# BioStat Studio S9 — Rollback App Code to Previous Verified Backup
# User SQLite projects and immutable raw snapshots (~/.biostat_studio/) are NEVER overwritten.
param(
    [string]$BackupName = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$backupsDir = Join-Path $Root "backups"

if (-not (Test-Path $backupsDir)) {
    throw "No backups directory found at $backupsDir"
}

if ([string]::IsNullOrWhiteSpace($BackupName)) {
    $latest = Get-ChildItem $backupsDir -Directory | Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { throw "No backup snapshots found inside $backupsDir" }
    $target = $latest.FullName
} else {
    $target = Join-Path $backupsDir $BackupName
}

if (-not (Test-Path (Join-Path $target "src"))) {
    throw "Invalid backup folder (missing src/): $target"
}

Write-Host "Rolling back app code from $target (user DB untouched)..."
$curSrc = Join-Path $Root "src"
Remove-Item -Recurse -Force $curSrc
Copy-Item -Recurse -Force (Join-Path $target "src") $curSrc
Copy-Item -Force (Join-Path $target "pyproject.toml"), (Join-Path $target "requirements.lock") $Root

& (Join-Path $PSScriptRoot "self_test.ps1")
exit $LASTEXITCODE
