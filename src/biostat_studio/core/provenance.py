"""Provenance hashing, ZERO-dependency standalone bundle export, and Methods generators."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from biostat_studio.core.models import AnalysisResult, AnalysisSpec, ColumnMeta


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonical_table_sha256(columns: list[ColumnMeta], rows: list[list[Any]]) -> str:
    """Deterministic SHA-256 over column metadata and exact cell contents."""
    payload = {
        "columns": [c.to_dict() for c in columns],
        "rows": rows,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def canonical_spec_sha256(spec: AnalysisSpec) -> str:
    encoded = json.dumps(spec.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def generate_methods_text(
    spec: AnalysisSpec,
    engine_version: str,
    package_versions: dict[str, str],
    input_sha256: str,
    n_summary: str,
    warnings: list[dict[str, Any]],
) -> tuple[str, str]:
    """Generate transparent RU and EN Methods drafts directly from verified run metadata."""
    opts = spec.options or {}
    conf = int(round(float(opts.get("confidence_level", 0.95)) * 100))
    alpha = float(opts.get("alpha", 1.0 - float(opts.get("confidence_level", 0.95))))
    pkg_str = ", ".join(f"{k} v{v}" for k, v in sorted(package_versions.items())) or engine_version
    short_sha = input_sha256[:12]

    warn_notes_en = ""
    warn_notes_ru = ""
    agg_warns = [w for w in warnings if w.get("code") == "EXPLICIT_AGGREGATION_APPLIED"]
    if agg_warns:
        warn_notes_en = f" Explicit aggregation before modeling was applied as configured: {agg_warns[0].get('message', '')}"
        warn_notes_ru = f" До моделирования была явно применена агрегация по настройке пользователя: {agg_warns[0].get('message', '')}"

    bio_warns = [w for w in warnings if w.get("code") == "BIOLOGICAL_UNIT_MEAN_SUMMARY"]
    if bio_warns:
        warn_notes_en += f" {bio_warns[0].get('message', '')}"
        warn_notes_ru += f" {bio_warns[0].get('message', '')}"

    excl_warns = [w for w in warnings if w.get("code") == "PRISM_EXCLUDED_MASKED"]
    if excl_warns:
        warn_notes_en += f" {excl_warns[0].get('message', '')}"
        warn_notes_ru += f" {excl_warns[0].get('message', '')}"

    pseudo_warns = [w for w in warnings if w.get("code") == "PSEUDOREPLICATION_WARNING"]
    if pseudo_warns:
        warn_notes_en += " CAUTION: nested replicates were detected; verify biological unit definition before publication."
        warn_notes_ru += " ВНИМАНИЕ: обнаружены вложенные повторности; проверьте определение биологической единицы перед публикацией."

    en = (
        f"Statistical analysis ({spec.method_id}) was performed offline using {spec.engine_id} "
        f"({engine_version}; packages: {pkg_str}) via BioStat Studio. "
        f"Data snapshot SHA-256: {short_sha}. Sample summary: {n_summary}. "
        f"Confidence intervals were computed at the {conf}% level (two-sided alpha = {alpha:g}). "
        f"Missing values were retained as missing (never imputed as zero), no automatic outlier removal "
        f"or silent method/engine switching was performed.{warn_notes_en}"
    )
    ru = (
        f"Статистический анализ ({spec.method_id}) выполнен офлайн с использованием движка {spec.engine_id} "
        f"({engine_version}; пакеты: {pkg_str}) в BioStat Studio. "
        f"Контрольная сумма снимка данных (SHA-256): {short_sha}. Выборка: {n_summary}. "
        f"Доверительные интервалы рассчитаны на уровне {conf}% (alpha = {alpha:g}). "
        f"Пропущенные значения сохранены как пропуски (без замены на нули); автоматическое удаление выбросов "
        f"и скрытое переключение метода/движка не применялись.{warn_notes_ru}"
    )
    return ru, en


def build_standalone_python_worker_source() -> str:
    """Return a self-contained copy of python_worker_cli.py with ZERO biostat_studio imports."""
    from biostat_studio.core.config import get_workers_dir
    src_path = get_workers_dir() / "python_worker_cli.py"
    code = src_path.read_text(encoding="utf-8")
    needle = "from biostat_studio.core.provenance import utc_now_iso"
    if needle not in code:
        raise RuntimeError(f"Standalone worker extraction failed: missing import line {needle!r}")
    replacement = (
        "from datetime import datetime, timezone\n\n"
        "def utc_now_iso() -> str:\n"
        "    return datetime.now(timezone.utc).isoformat(timespec='seconds')\n"
    )
    out = code.replace(needle, replacement, 1)
    if "biostat_studio" in out:
        raise RuntimeError("Standalone worker still contains 'biostat_studio' references!")
    return out


def build_reproducible_python_script(
    spec: AnalysisSpec,
    data_filename: str = "data.csv",
    spec_filename: str = "spec.json",
) -> str:
    """Emit a standalone script that runs WITHOUT BioStat Studio installed."""
    return f'''"""Standalone reproducible analysis script generated by BioStat Studio.
Runs on ANY PC with standard scientific Python — BioStat Studio does NOT need to be installed!

Usage:
    python analysis.py

Method: {spec.method_id}
Engine: {spec.engine_id}
"""
import json
from pathlib import Path
import pandas as pd
from standalone_worker import execute_analysis

HERE = Path(__file__).resolve().parent

if __name__ == "__main__":
    spec = json.loads((HERE / {spec_filename!r}).read_text(encoding="utf-8"))
    df = pd.read_csv(HERE / {data_filename!r}, keep_default_na=True)
    result = execute_analysis(df, spec)
    out = HERE / "reproduced_result.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"Status: {{result.get('status')}} -> {{out}}")
'''


def build_reproducible_r_script(
    spec: AnalysisSpec,
    data_filename: str = "data.csv",
    spec_filename: str = "spec.json",
) -> str:
    """Emit a standalone R script that runs WITHOUT BioStat Studio installed."""
    return f'''# Standalone reproducible R script generated by BioStat Studio
# Runs on ANY PC with R + required packages — BioStat Studio is NOT required!
# Usage: Rscript analysis.R
# Method: {spec.method_id}
# Engine: {spec.engine_id}

args_dir <- if (interactive()) getwd() else dirname(normalizePath(sub("^--file=", "", grep("^--file=", commandArgs(trailingOnly = FALSE), value = TRUE)[1])))
Sys.setenv(BIOSTAT_R_SCRIPTS_DIR = file.path(args_dir, "r_scripts"))
source(file.path(args_dir, "r_scripts", "runner.R"), local = FALSE)
run_biostat_job(
  spec_path = file.path(args_dir, {spec_filename!r}),
  data_path = file.path(args_dir, {data_filename!r}),
  out_path  = file.path(args_dir, "reproduced_result.json")
)
'''


def export_standalone_zip_bundle(
    zip_path: str | Path,
    spec: AnalysisSpec,
    result: AnalysisResult,
    columns: list[ColumnMeta],
    rows: list[list[Any]],
) -> Path:
    """Create a completely self-contained reproducible ZIP archive runnable without BioStat Studio."""
    out_p = Path(zip_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c.name for c in columns])
    for row in rows:
        w.writerow(["" if v is None else v for v in row])

    req_lines = [
        f"{k}=={v}"
        for k, v in sorted(result.package_versions.items())
        if k.lower() not in ("python", "r") and v != "not_installed"
    ]

    spec_payload = dict(spec.to_dict())
    if result.generated_script_lang == "r":
        from biostat_studio.core.registry import get_engine
        spec_payload["required_packages"] = list(get_engine(spec.method_id, spec.engine_id).packages)

    with zipfile.ZipFile(out_p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.csv", buf.getvalue())
        zf.writestr("spec.json", json.dumps(spec_payload, ensure_ascii=False, indent=2))
        zf.writestr("result.json", json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        zf.writestr("METHODS_EN.txt", result.methods_text_en)
        zf.writestr("METHODS_RU.txt", result.methods_text_ru)
        if result.generated_script_lang == "r":
            from biostat_studio.core.config import get_r_scripts_dir
            zf.writestr("analysis.R", build_reproducible_r_script(spec))
            r_dir = get_r_scripts_dir()
            for rfile in ("runner.R", "methods_core.R", "methods_bio.R"):
                zf.writestr(f"r_scripts/{rfile}", (r_dir / rfile).read_text(encoding="utf-8"))
        else:
            zf.writestr("standalone_worker.py", build_standalone_python_worker_source())
            zf.writestr("analysis.py", build_reproducible_python_script(spec))
            zf.writestr("requirements.txt", "\n".join(req_lines) + "\n")
    return out_p


def format_result_passport(result: AnalysisResult) -> str:
    """Single-block plain-text provenance passport for Results panel and reports."""
    pkgs = ", ".join(f"{k}={v}" for k, v in sorted(result.package_versions.items())) or "n/a"
    return (
        f"Engine: {result.engine_id} ({result.engine_version}) | "
        f"Method: {result.method_id} | "
        f"Run: {result.run_id} | "
        f"Table rev: {result.table_revision} | "
        f"SHA-256: {result.input_sha256[:12]} | "
        f"Time: {result.timestamp_utc} ({result.duration_ms:.1f} ms) | "
        f"Validation: {result.validated_status} | "
        f"Packages: {pkgs}"
    )
