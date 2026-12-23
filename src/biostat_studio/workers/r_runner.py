"""Isolated Rscript subprocess runner (strict fail-closed contract — NEVER rpy2).

Architectural guarantee:
- If Rscript is missing or a required R package is not installed, returns an
  explicit structured error (`R_NOT_INSTALLED` / `MISSING_R_PACKAGE`) and NEVER
  silently falls back to Python.
"""

from __future__ import annotations

import csv
import json
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from biostat_studio.core.config import find_rscript, get_r_scripts_dir
from biostat_studio.core.models import AnalysisResult, AnalysisSpec, ColumnMeta
from biostat_studio.core.provenance import (
    build_reproducible_r_script,
    generate_methods_text,
    utc_now_iso,
)
from biostat_studio.core.registry import get_engine


def _write_csv(path: Path, columns: list[ColumnMeta], rows: list[list[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([c.name for c in columns])
        for row in rows:
            w.writerow(["" if v is None else v for v in row])


def probe_r_packages(packages: list[str], rscript_exe: str | None = None) -> dict[str, Any]:
    """Read-only check of R version and installed packages."""
    exe = find_rscript() if rscript_exe is None else rscript_exe
    if not exe:
        return {"installed": False, "r_version": None, "packages": {p: None for p in packages}}
    pkg_vec = ", ".join(f'"{p}"' for p in packages)
    expr = (
        f'pkgs <- c({pkg_vec}); '
        'out <- sapply(pkgs, function(p) if (requireNamespace(p, quietly=TRUE)) as.character(utils::packageVersion(p)) else ""); '
        'cat(paste0("R_VER=", R.version.string, "\\n")); '
        'for (nm in names(out)) cat(paste0(nm, "=", out[[nm]], "\\n"))'
    )
    proc = subprocess.run([exe, "--vanilla", "-e", expr], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
    r_ver = None
    found: dict[str, str | None] = {}
    for line in proc.stdout.splitlines():
        if line.startswith("R_VER="):
            r_ver = line.split("=", 1)[1].strip()
        elif "=" in line:
            k, v = line.split("=", 1)
            found[k.strip()] = v.strip() or None
    return {"installed": True, "rscript_exe": exe, "r_version": r_ver, "packages": found}


def run_r_analysis(
    spec: AnalysisSpec,
    columns: list[ColumnMeta],
    rows: list[list[Any]],
    table_revision: int,
    input_sha256: str,
    rscript_exe: str | None = None,
    timeout_s: int = 180,
) -> AnalysisResult:
    """Run an R analysis strictly via isolated Rscript subprocess."""
    run_id = f"run_{uuid.uuid4().hex[:10]}"
    eng = get_engine(spec.method_id, spec.engine_id)
    exe = find_rscript() if rscript_exe is None else rscript_exe

    if not exe:
        pkgs_hint = ", ".join(f'"{p}"' for p in (*eng.packages, "jsonlite"))
        return AnalysisResult(
            run_id=run_id,
            analysis_id=spec.analysis_id,
            table_id=spec.table_id,
            table_revision=table_revision,
            input_sha256=input_sha256,
            status="error",
            engine_id=spec.engine_id,
            engine_version="not_installed",
            method_id=spec.method_id,
            timestamp_utc=utc_now_iso(),
            duration_ms=0.0,
            error_code="R_NOT_INSTALLED",
            error_message=(
                f"R / Rscript is not installed on this PC. Engine '{spec.engine_id}' "
                f"requires R with packages [{', '.join(eng.packages)}]. "
                f"BioStat Studio NEVER falls back silently to Python. "
                f"Install R and run: install.packages(c({pkgs_hint}))"
            ),
            provenance={"runtime": "rscript_subprocess", "silent_fallback": False},
            generated_script_lang="r",
            generated_script=build_reproducible_r_script(spec),
        )

    runner_r = get_r_scripts_dir() / "runner.R"
    with tempfile.TemporaryDirectory(prefix="biostat_r_") as tmp:
        tdir = Path(tmp)
        spec_path = tdir / "spec.json"
        data_path = tdir / "data.csv"
        out_path = tdir / "result.json"
        spec_payload = dict(spec.to_dict())
        spec_payload["required_packages"] = list(eng.packages)
        spec_path.write_text(json.dumps(spec_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        _write_csv(data_path, columns, rows)

        cmd = [
            exe,
            "--vanilla",
            str(runner_r),
            "--spec",
            str(spec_path),
            "--data",
            str(data_path),
            "--out",
            str(out_path),
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            encoding="utf-8",
            errors="replace",
        )
        if not out_path.exists():
            stderr = (proc.stderr or proc.stdout or f"Exit code {proc.returncode}").strip()
            code = "MISSING_R_PACKAGE" if "jsonlite" in stderr.lower() else "R_WORKER_CRASH"
            return AnalysisResult(
                run_id=run_id,
                analysis_id=spec.analysis_id,
                table_id=spec.table_id,
                table_revision=table_revision,
                input_sha256=input_sha256,
                status="error",
                engine_id=spec.engine_id,
                engine_version="Rscript",
                method_id=spec.method_id,
                timestamp_utc=utc_now_iso(),
                duration_ms=0.0,
                error_code=code,
                error_message=stderr,
                provenance={"runtime": "rscript_subprocess", "silent_fallback": False},
                generated_script_lang="r",
                generated_script=build_reproducible_r_script(spec),
            )
        payload = json.loads(out_path.read_text(encoding="utf-8"))

    warnings = list(payload.get("warnings", []))
    methods_ru, methods_en = generate_methods_text(
        spec=spec,
        engine_version=str(payload.get("engine_version", "R")),
        package_versions=dict(payload.get("package_versions", {})),
        input_sha256=input_sha256,
        n_summary=str(payload.get("n_summary", "")),
        warnings=warnings,
    )
    return AnalysisResult(
        run_id=run_id,
        analysis_id=spec.analysis_id,
        table_id=spec.table_id,
        table_revision=table_revision,
        input_sha256=input_sha256,
        status=str(payload.get("status", "error")),
        engine_id=str(payload.get("engine_id", spec.engine_id)),
        engine_version=str(payload.get("engine_version", "")),
        method_id=str(payload.get("method_id", spec.method_id)),
        timestamp_utc=str(payload.get("timestamp_utc", utc_now_iso())),
        duration_ms=float(payload.get("duration_ms", 0.0)),
        error_code=str(payload.get("error_code", "")),
        error_message=str(payload.get("error_message", "")),
        package_versions=dict(payload.get("package_versions", {})),
        metrics=dict(payload.get("metrics", {})),
        summary_tables=list(payload.get("summary_tables", [])),
        assumptions=list(payload.get("assumptions", [])),
        warnings=warnings,
        provenance={"n_summary": payload.get("n_summary", ""), "runtime": "rscript_subprocess", "silent_fallback": False},
        generated_script_lang="r",
        generated_script=build_reproducible_r_script(spec),
        methods_text_ru=methods_ru,
        methods_text_en=methods_en,
        is_stale=False,
        validated_status="unvalidated",
    )
