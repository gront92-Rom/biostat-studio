# BioStat Studio v1.0 — Architecture & S0 Environment Audit

## 1. Purpose
Offline-first desktop biostatistics studio combining a familiar **GraphPad Prism / Excel spreadsheet workflow** with isolated, verified **Python** and **R** statistical engines, immutable raw-data provenance, and first-class support for nested biomedical data (donors/animals/hearts → cells/ROIs → repeated measurements).

**No AI is used in S0–S7.** Every statistical computation runs strictly through official, version-locked R or Python libraries.

## 2. S0 Environment Audit (`MiCAM-PC`, 2026-12-23)
| Component | Status | Notes |
| :--- | :--- | :--- |
| Project root | Isolated | `C:\Users\MiCAM\.gemini\antigravity\scratch\biostat-studio` |
| Dedicated Python | `CPython 3.12.14` via `uv` | Isolated `.venv`; system Python 3.10 and microscope env untouched |
| Free disk (`C:`) | `24.7 GB` | Lightweight `.venv` + optional R user runtime |
| System Python quirk | `pandas 1.4.2` + `numpy 1.26.4` | Avoided completely by isolated `.venv` (`requirements.lock`) |
| `R` / `Rscript` | Checked in S3 | Invoked strictly via isolated subprocess (`Rscript`), never `rpy2` |
| GraphPad Prism | Found (read-only) | Prism `8.0.1` (`C:\Program Files\GraphPad\Prism 8\prism.exe`) and Prism `6.0.1` — future S6 offline validation adapter only |

## 3. Architectural Prohibitions (Enforced in Code & Tests)
1. **No custom reimplementation** of standard statistical tests — official libraries only.
2. **No silent switching** between engines (`R` ↔ `Python`) or methods (`RM-ANOVA` ↔ `Mixed-effects`). Missing runtime/package fails loudly with `R_NOT_INSTALLED` / `MISSING_R_PACKAGE` / `MISSING_PYTHON_PACKAGE`.
3. **No silent `afex` aggregation** — `fun_aggregate = NULL` by default; duplicate observations per `(subject, within)` fail loudly unless explicitly opted in and recorded in provenance.
4. **No automatic outlier removal** anywhere in the pipeline.
5. **No automatic test selection for p-hacking** — assumption checks (Shapiro-Wilk, Levene) are strictly advisory.
6. **No implicit pooling** of technical and biological replicates — `subject_id` (Animal/Donor/Patient) and `subunit_id` (Cell/ROI) stay linked in both Spreadsheet and Structured views, raising `PSEUDOREPLICATION_WARNING` on naive tests.
7. **No overwriting raw data** — SQLite enforces `BEFORE UPDATE/DELETE` abort triggers on `table_snapshots`. Every edit creates a revision and marks downstream analyses/graphs `is_stale = 1`.
8. **No publication export** of results or figures marked `is_stale` or `status != "ok"` (`ExportBlockedError`).

## 4. Roadmap
- **S0:** Environment audit, isolated `.venv`, `requirements.lock`, `ARCHITECTURE.md`
- **S1:** PySide6 Spreadsheet workbench (`QTableView + QAbstractTableModel`, Excel `Ctrl+C`/`Ctrl+V`, auto-expand, grouped headers, transpose, Undo/Redo, blank ≠ 0, 50k+ rows, SQLite immutable snapshots, dual view)
- **S2:** Isolated Python statistical worker (`SciPy`, `Statsmodels`, `Pingouin`, `Scikit-learn`) + executable `.py` script generation
- **S3:** Isolated `Rscript` worker (`stats`, `afex`, `car`, `lme4` + `lmerTest`, `emmeans`, `glmmTMB`, `drc`, `effectsize`) with strict fail-closed guards + executable `.R` script generation
- **S4:** Biomedical data model (`Donor/Animal/Cell` hierarchy, nested, repeated measures, pseudoreplication warnings)
- **S5:** Linked Analyses & Graphs (`SuperPlot`, paired plot, grouped scatter, dose-response)
- **S6:** Validation suite (NIST StRD, R ↔ Python cross-check, optional Prism 8 script adapter)
- **S7:** Publication export (SVG/PDF/TIFF, tables, Methods draft EN/RU, standalone reproducible ZIP bundle)
- **S8:** Optional AI assistant layered strictly on top of verified offline engine
