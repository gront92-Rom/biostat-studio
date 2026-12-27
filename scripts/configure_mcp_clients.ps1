param(
    [switch]$ApplyCodex,
    [switch]$ApplyAntigravity,
    [string]$DbPath = ""
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PyExe = (Join-Path $RepoRoot ".venv\Scripts\python.exe") -replace "\\", "/"

$ArgsList = @("-m", "biostat_studio.mcp_server")
if ($DbPath -ne "") {
    $NormDb = $DbPath -replace "\\", "/"
    $ArgsList += @("--db", $NormDb)
}

$CodexArgs = ($ArgsList + @("--client", "codex")) | ForEach-Object { "`"$_`"" }
$CodexSnippet = @"
[mcp_servers.biostat]
command = "$PyExe"
args = [$($CodexArgs -join ", ")]
tool_timeout_sec = 600
"@

$AgyPath = Join-Path $env:USERPROFILE ".gemini\antigravity\mcp_config.json"
$CodexPath = Join-Path $env:USERPROFILE ".codex\config.toml"

Write-Host "=== BioStat Studio MCP Client Configurator ===" -ForegroundColor Cyan
Write-Host "Python : $PyExe"
Write-Host "Codex  : $CodexPath (Apply=$ApplyCodex)"
Write-Host "Antigravity: $AgyPath (Apply=$ApplyAntigravity)"
Write-Host ""

if (-not $ApplyCodex -and -not $ApplyAntigravity) {
    Write-Host "[DRY RUN] No files modified. Re-run with -ApplyCodex and/or -ApplyAntigravity to write." -ForegroundColor Yellow
    Write-Host "`n--- Codex TOML snippet ---`n$CodexSnippet"
    Write-Host "`n--- Antigravity JSON snippet ---"
    $PreviewObj = @{
        mcpServers = @{
            biostat = @{
                command = $PyExe
                args = ($ArgsList + @("--client", "antigravity"))
            }
        }
    }
    $PreviewObj | ConvertTo-Json -Depth 5 | Write-Host
    exit 0
}

if ($ApplyCodex) {
    $Dir = Split-Path -Parent $CodexPath
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    if (Test-Path $CodexPath) {
        Copy-Item $CodexPath "$CodexPath.bak" -Force
        $Existing = Get-Content $CodexPath -Raw
        if ($Existing -match "\[mcp_servers\.biostat\]") {
            Write-Host "Codex config already contains [mcp_servers.biostat] — skipped (backup saved)." -ForegroundColor Yellow
        } else {
            Add-Content -Path $CodexPath -Value "`n$CodexSnippet`n" -Encoding UTF8
            Write-Host "Updated $CodexPath (backup at $CodexPath.bak)" -ForegroundColor Green
        }
    } else {
        Set-Content -Path $CodexPath -Value "$CodexSnippet`n" -Encoding UTF8
        Write-Host "Created $CodexPath" -ForegroundColor Green
    }
}

if ($ApplyAntigravity) {
    $Dir = Split-Path -Parent $AgyPath
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    $RootObj = @{}
    if (Test-Path $AgyPath) {
        Copy-Item $AgyPath "$AgyPath.bak" -Force
        $Parsed = Get-Content $AgyPath -Raw | ConvertFrom-Json
        if ($null -ne $Parsed) {
            foreach ($prop in $Parsed.PSObject.Properties) {
                $RootObj[$prop.Name] = $prop.Value
            }
        }
    }
    if (-not $RootObj.ContainsKey("mcpServers") -or $null -eq $RootObj["mcpServers"]) {
        $RootObj["mcpServers"] = @{}
    }
    $Servers = @{}
    foreach ($prop in $RootObj["mcpServers"].PSObject.Properties) {
        $Servers[$prop.Name] = $prop.Value
    }
    $Servers["biostat"] = @{
        command = $PyExe
        args = ($ArgsList + @("--client", "antigravity"))
    }
    $RootObj["mcpServers"] = $Servers
    $RootObj | ConvertTo-Json -Depth 10 | Set-Content -Path $AgyPath -Encoding UTF8
    Write-Host "Updated $AgyPath" -ForegroundColor Green
}
