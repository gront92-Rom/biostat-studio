"""Tests for Rscript worker contract: fail-closed behavior and strict non-silent guards."""

from __future__ import annotations

from pathlib import Path

from biostat_studio.core.config import find_rscript, get_r_scripts_dir
from biostat_studio.core.models import AnalysisSpec, ColumnMeta, ColumnRole
from biostat_studio.workers.r_runner import run_r_analysis


def test_r_worker_never_falls_back_silently_when_missing() -> None:
    cols = [ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    rows = [["A", 1.0], ["A", 1.2], ["B", 2.0], ["B", 2.2]]
    spec = AnalysisSpec(
        analysis_id="anl_r_test",
        project_id="prj",
        table_id="tbl",
        name="R LMM",
        method_id="mixed_effects",
        engine_id="r_lme4",
        role_mapping={"value_col": "Y", "group_col": "G", "subject_col": "S"},
    )
    # Explicitly pass non-existent Rscript path to verify fail-closed contract even on PCs with R installed
    res = run_r_analysis(spec, cols, rows, table_revision=1, input_sha256="abc123", rscript_exe="")
    if not find_rscript():
        assert res.status == "error"
        assert res.error_code == "R_NOT_INSTALLED"
        assert res.provenance["silent_fallback"] is False
        assert "install.packages" in res.error_message
        assert "runner.R" in res.generated_script


def test_r_scripts_enforce_explicit_afex_and_package_guards() -> None:
    sdir = get_r_scripts_dir()
    runner_txt = (sdir / "runner.R").read_text(encoding="utf-8")
    core_txt = (sdir / "methods_core.R").read_text(encoding="utf-8")
    bio_txt = (sdir / "methods_bio.R").read_text(encoding="utf-8")

    assert "MISSING_R_PACKAGE" in runner_txt
    assert "fun_agg <- NULL" in core_txt
    assert "DUPLICATE_WITHIN_SUBJECT_REPLICATES" in core_txt
    assert "RM_MISSING_VALUES" in core_txt
    assert "contr.sum" in core_txt
    assert "glmmTMB::glmmTMB" in bio_txt
    assert "drc::drm" in bio_txt
    assert "offset(log(exp_val))" in bio_txt
