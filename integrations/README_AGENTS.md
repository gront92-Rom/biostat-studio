# BioStat Studio — Agent Integration (MCP, CLI & Python API)

BioStat Studio v0.6 exposes one shared headless statistical core (`BioStatService`) across:

1. **MCP Server (`python -m biostat_studio.mcp_server`)** — 17 tools over `stdio` JSON-RPC 2.0 (or optional local HTTP via `--transport http --host 127.0.0.1 --port 8765`).
2. **CLI (`python -m biostat_studio.cli`)** — machine-readable JSON stdout for batch jobs and scripts.
3. **Python API (`from biostat_studio.api import BioStatService`)** — direct integration into scientific scripts.

## Non-Invasive Client Setup

Templates are provided without modifying global configs automatically:
- Codex: `integrations/codex_config.toml`
- Antigravity: `integrations/antigravity_mcp_config.json`

To preview or apply safely with `.bak` backups:
```powershell
# Dry-run preview (default, modifies nothing)
.\scripts\configure_mcp_clients.ps1

# Apply explicitly to Codex and/or Antigravity
.\scripts\configure_mcp_clients.ps1 -ApplyCodex -ApplyAntigravity
```

## Optional Local Streamable HTTP Mode
```powershell
.\.venv\Scripts\python.exe -m biostat_studio.mcp_server --transport http --host 127.0.0.1 --port 8765
```
Health check: `http://127.0.0.1:8765/health`

## Mandatory Scientific Guards
All non-GUI callers (`python_api`, `cli`, `mcp`) are audited in SQLite (`agent_audit_log`) and enforced identically:
- Raw dataset modifications are **disabled by default** (`modify_original_datasets = False`).
- Forged `source="verified"` comparison brackets are rejected (`FORGED_VERIFIED_BRACKET_BLOCKED`).
- Naive flat tests on nested biological-unit data are blocked (`PSEUDOREPLICATION_BLOCKED`).
- Sweeping >3 distinct hypothesis tests on the same `(table_id, revision)` is blocked (`PHACKING_SWEEP_BLOCKED`).
- Stale/errored graphs and layouts refuse publication export (`ExportBlockedError`).
