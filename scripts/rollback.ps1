# BioStat Studio S9 — Atomic Rollback to Previous Verified Backup
# User SQLite projects and immutable raw snapshots (~/.biostat_studio/) are NEVER touched.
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
    # Prevent path traversal outside backups\
    if ($BackupName -ne (Split-Path -Leaf $BackupName) -or $BackupName.Contains("..")) {
        throw "Invalid BackupName (path traversal rejected): $BackupName"
    }
    $target = Join-Path $backupsDir $BackupName
}

if (-not (Test-Path (Join-Path $target "src"))) {
    throw "Invalid backup folder (missing src/): $target"
}

Write-Host "Rolling back app code from $target via copy-then-swap (user DB untouched)..."
$curSrc = Join-Path $Root "src"
$stageSrc = Join-Path $Root "src_rollback_stage"
$oldSrc = Join-Path $Root "src_previous_tmp"
if (Test-Path $stageSrc) { Remove-Item -Recurse -Force $stageSrc }
if (Test-Path $oldSrc) { Remove-Item -Recurse -Force $oldSrc }

Copy-Item -Recurse -Force (Join-Path $target "src") $stageSrc
if ((Get-ChildItem -Recurse -File $stageSrc).Count -eq 0) {
    Remove-Item -Recurse -Force $stageSrc
    throw "Staged rollback copy is empty; aborting before touching src/"
}

Rename-Item -Path $curSrc -NewName "src_previous_tmp"
try {
    Rename-Item -Path $stageSrc -NewName "src"
    Remove-Item -Recurse -Force $oldSrc
} catch {
    if (Test-Path $oldSrc) {
        if (Test-Path $curSrc) { Remove-Item -Recurse -Force $curSrc }
        Rename-Item -Path $oldSrc -NewName "src"
    }
    throw
}

foreach ($opt in @("pyproject.toml", "requirements.lock")) {
    $p = Join-Path $target $opt
    if (Test-Path $p) { Copy-Item -Force $p (Join-Path $Root $opt) }
}
foreach ($optDir in @("scripts", "tests")) {
    $d = Join-Path $target $optDir
    if (Test-Path $d) {
        Copy-Item -Recurse -Force $d $Root
    }
}

& (Join-Path $PSScriptRoot "self_test.ps1")
exit $LASTEXITCODE
