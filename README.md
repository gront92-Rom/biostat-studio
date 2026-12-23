# BioStat Studio v0.1 (S0–S3 Foundation)

Offline-first PySide6 desktop biostatistics workbench modeled after the **GraphPad Prism / Excel spreadsheet workflow**, backed by isolated **Python** and **Rscript** workers and immutable SQLite provenance.

## Quick Launch
Double-click `run_biostat.bat` or run:
```powershell
cd C:\Users\MiCAM\.gemini\antigravity\scratch\biostat-studio
.\.venv\Scripts\python.exe -m biostat_studio
```

## Optional R Installation (for S3 R Engine)
`Rscript` is isolated as a subprocess (never `rpy2`). Without R installed, selecting an R engine fails loudly with `R_NOT_INSTALLED` (never silently falls back to Python).

To enable the R engines on Windows (requires admin approval):
```powershell
winget install --id RProject.R
```
Then inside R:
```r
install.packages(c("jsonlite", "car", "afex", "lme4", "lmerTest", "emmeans", "glmmTMB", "drc", "effectsize"))
```

## Running Tests
```powershell
.\.venv\Scripts\pytest.exe
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the locked design rules, S0 audit, and S0–S8 roadmap.
