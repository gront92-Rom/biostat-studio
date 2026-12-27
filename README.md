# BioStat Studio v0.6.0

[![License: MIT](https://img.shields.io/badge/License-MIT-1f7a68.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-0072B2.svg)](pyproject.toml)
[![Platform: Windows x64](https://img.shields.io/badge/Windows-x64%20Standalone%20.exe-2d6491.svg)](https://github.com/gront92-Rom/biostat-studio/releases/latest)

**Offline-first scientific biostatistics & publication-figure platform** combining a GraphPad Prism / Excel spreadsheet workflow with isolated **Python** & **R** engines, immutable SQLite provenance, true physical-mm WYSIWYG figures, and an AI-agent-ready **Python API, CLI & 17-tool MCP Server**.

> **Для студентов (Russian Quickstart):** см. пошаговую инструкцию [STUDENT_GUIDE_RU.md](STUDENT_GUIDE_RU.md) или скачайте готовый `.exe` из [GitHub Releases](https://github.com/gront92-Rom/biostat-studio/releases/latest).

---

## Download & Quick Start (Students & Researchers)

### Option 1 — Zero-Install Windows App (Recommended for Students)
1. Download **`BioStatStudio-v0.6.0-Windows-x64.zip`** from [**GitHub Releases**](https://github.com/gront92-Rom/biostat-studio/releases/latest).
2. Extract to any folder (e.g. `C:\BioStatStudio`) and double-click **`BioStatStudio.exe`** — no Python installation required.

### Option 2 — Lightweight Source Package (`< 2 MB`, 1-Click Setup)
1. Download **`BioStatStudio-v0.6.0-Source-QuickInstall.zip`** from [GitHub Releases](https://github.com/gront92-Rom/biostat-studio/releases/latest) or clone:
   ```powershell
   git clone https://github.com/gront92-Rom/biostat-studio.git
   cd biostat-studio
   ```
2. Double-click **`install_and_run.bat`** (creates an isolated `.venv` automatically and launches the app).

---

## Key Capabilities

| Area | What BioStat Studio Provides |
| --- | --- |
| **Data & Provenance** | Excel-like Spreadsheet + synchronized Structured View, CSV/TSV/XLSX & read-only GraphPad Prism `.pzfx` import, blank ≠ zero guarantee, immutable SQLite rev-1 raw snapshots, SHA-256 tracking, automatic `STALE` invalidation |
| **Verified Statistics (16 Methods)** | Welch/Student & Paired *t*-test, Mann–Whitney, Wilcoxon, Kruskal–Wallis, One-way / Two-way / RM ANOVA (Type III SS + multiplicity), Linear Mixed Effects (`lme4`/`lmerTest` & `statsmodels`), Count GLMM with exposure offset (`glmmTMB`), 4PL/5PL Dose–Response (`drc`/`scipy`), Correlation, Nonlinear Regression, Effect Size, PCA — 4/4 NIST StRD certified |
| **Scientific Guards** | Pseudoreplication detection & blocking on nested biological units (`Animal`/`Donor`), explicit biological-unit mean summary option, anti-p-hacking audit trail, zero silent fallback between R and Python, standalone reproducible ZIP export + auto EN/RU Methods text |
| **Publication Figures (12 Modes)** | 7 core plot types (XY/Dose–Response, Traces, Grouped Scatter, Bar+Points, Box+Points, Paired, Hierarchical SuperPlot) + 5 Cardiac Physiology Toolkit modes (Kinetic Trace with L-scale/pacing/drug bar, Spark Rate with exposure offset & zero-cell retention, Bland–Altman, Poincaré SD1/SD2, APD Restitution) |
| **True WYSIWYG & PowerPoint** | Exact physical-mm canvas (`Journal 90 mm`, `Nature 89 mm`, `Biophysical / IEEE`, `Grant 72 mm`, `Large Text 14–16 pt`, `Slide 16:9`), 4-tab per-element inspector (`Axes & Text`, `Elements`, `Stats`, `Bio/Cardio`), full X & Y axis scaling/tick steps, 1-click **Copy for PowerPoint** (`300 dpi` PNG+DIB, `Ctrl+Shift+C`), 6-dimension QC Audit, verified SVG / PDF (TrueType) / EPS / PNG / TIFF-LZW export, multi-panel `Layout (A–D)` |
| **Agent-Ready Platform** | Unified headless `BioStatService` Python API, machine-readable JSON CLI (`python -m biostat_studio.cli`), zero-dependency 17-tool MCP Server (`python -m biostat_studio.mcp_server` for Codex & Antigravity), two-way GUI sync, and `Agent Center` permissions & audit log |

---

## Optional R Engines (`lme4`, `afex`, `car`, `emmeans`, `glmmTMB`, `drc`)

R is optional and strictly isolated via `Rscript` subprocess (never `rpy2`). Without R installed, Python engines work out of the box and R engines fail loudly (`R_NOT_INSTALLED`) instead of silently switching.

```powershell
winget install --id RProject.R
Rscript .\scripts\install_r_packages.R
```

## Headless Python API, CLI & MCP Server

```powershell
# Machine-readable JSON CLI
.\.venv\Scripts\python.exe -m biostat_studio.cli --pretty projects
.\.venv\Scripts\python.exe -m biostat_studio.cli --pretty methods

# Start local stdio MCP Server (17 tools) for Codex / Antigravity
.\.venv\Scripts\python.exe -m biostat_studio.mcp_server
```

See [integrations/README_AGENTS.md](integrations/README_AGENTS.md) and [ARCHITECTURE.md](ARCHITECTURE.md) for MCP client setup and architectural guarantees.

## Running Automated Tests

```powershell
.\.venv\Scripts\pytest.exe
```

## License

Released under the [MIT License](LICENSE).
