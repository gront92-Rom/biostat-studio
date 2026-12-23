"""Subprocess client invoking the isolated Python statistical worker."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from biostat_studio.core.models import AnalysisResult, AnalysisSpec, ColumnMeta
from biostat_studio.core.provenance import (
    build_reproducible_python_script,
    generate_methods_text,
    utc_now_iso,
)


def _write_csv(path: Path, columns: list[ColumnMeta], rows: list[list[Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([c.name for c in columns])
        for row in rows:
            w.writerow(["" if v is None else v for v in row])


def run_python_analysis(
    spec: AnalysisSpec,
    columns: list[ColumnMeta],
    rows: list[list[Any]],
    table_revision: int,
    input_sha256: str,
    timeout_s: int = 120,
) -> AnalysisResult:
    """Execute analysis in a fresh subprocess of the isolated .venv Python."""
    run_id = f"run_{uuid.uuid4().hex[:10]}"
    with tempfile.TemporaryDirectory(prefix="biostat_py_") as tmp:
        tdir = Path(tmp)
        spec_path = tdir / "spec.json"
        data_path = tdir / "data.csv"
        out_path = tdir / "result.json"
        spec_path.write_text(json.dumps(spec.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        _write_csv(data_path, columns, rows)

        if getattr(sys, "frozen", False):
            # In PyInstaller frozen builds sys.executable is the GUI binary (cannot run `-m`).
            # Execute the identical worker function in-process with the exact same CSV/JSON contract.
            import pandas as pd
            from biostat_studio.workers.python_worker_cli import execute_analysis
            df = pd.read_csv(data_path, keep_default_na=True)
            payload = execute_analysis(df, spec.to_dict())
            runtime_mode = "python_frozen_inprocess"
        else:
            cmd = [
                sys.executable,
                "-m",
                "biostat_studio.workers.python_worker_cli",
                "--spec",
                str(spec_path),
                "--data",
                str(data_path),
                "--out",
                str(out_path),
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    encoding="utf-8",
                    errors="replace",
                )
            except subprocess.TimeoutExpired:
                return AnalysisResult(
                    run_id=run_id,
                    analysis_id=spec.analysis_id,
                    table_id=spec.table_id,
                    table_revision=table_revision,
                    input_sha256=input_sha256,
                    status="error",
                    engine_id=spec.engine_id,
                    engine_version=f"Python {'.'.join(map(str, sys.version_info[:3]))}",
                    method_id=spec.method_id,
                    timestamp_utc=utc_now_iso(),
                    duration_ms=float(timeout_s * 1000.0),
                    error_code="PYTHON_WORKER_TIMEOUT",
                    error_message=f"Python worker exceeded timeout ({timeout_s}s).",
                )
            if not out_path.exists():
                return AnalysisResult(
                    run_id=run_id,
                    analysis_id=spec.analysis_id,
                    table_id=spec.table_id,
                    table_revision=table_revision,
                    input_sha256=input_sha256,
                    status="error",
                    engine_id=spec.engine_id,
                    engine_version=f"Python {'.'.join(map(str, sys.version_info[:3]))}",
                    method_id=spec.method_id,
                    timestamp_utc=utc_now_iso(),
                    duration_ms=0.0,
                    error_code="PYTHON_WORKER_CRASH",
                    error_message=(proc.stderr or proc.stdout or f"Exit code {proc.returncode}").strip(),
                )
            payload = json.loads(out_path.read_text(encoding="utf-8"))
            runtime_mode = "python_subprocess"

    warnings = list(payload.get("warnings", []))
    methods_ru, methods_en = generate_methods_text(
        spec=spec,
        engine_version=str(payload.get("engine_version", "Python")),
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
        provenance={"n_summary": payload.get("n_summary", ""), "runtime": runtime_mode},
        generated_script_lang="python",
        generated_script=build_reproducible_python_script(spec),
        methods_text_ru=methods_ru,
        methods_text_en=methods_en,
        is_stale=False,
        validated_status="unvalidated",
    )
