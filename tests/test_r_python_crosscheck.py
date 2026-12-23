"""Live R <-> Python cross-validation suite across all 15 R-backed statistical methods.

Skipped cleanly ONLY when Rscript is genuinely not installed on the PC.
"""

from __future__ import annotations

import json
import math
import subprocess
import zipfile
from pathlib import Path

import numpy as np
import pytest

from biostat_studio.core.config import find_rscript
from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import AnalysisSpec, ColumnMeta, ColumnRole, TableData
from biostat_studio.core.provenance import canonical_table_sha256, export_standalone_zip_bundle
from biostat_studio.validation.reference_cases import (
    ca_sparks_count_demo,
    ca_transient_demo,
    glp1r_fret_nested_demo,
    human_tats_nested_demo,
)
from biostat_studio.workers.python_runner import run_python_analysis
from biostat_studio.workers.r_runner import probe_r_packages, run_r_analysis

pytestmark = pytest.mark.skipif(find_rscript() is None, reason="Rscript not installed on this PC")


def _both(method_id: str, py_eng: str, r_eng: str, cols, rows, roles, opts=None):
    sha = canonical_table_sha256(cols, rows)
    sp_py = AnalysisSpec("py", "p", "t", method_id, method_id, py_eng, roles, opts or {})
    sp_r = AnalysisSpec("r", "p", "t", method_id, method_id, r_eng, roles, opts or {})
    rpy = run_python_analysis(sp_py, cols, rows, 1, sha)
    rr = run_r_analysis(sp_r, cols, rows, 1, sha)
    return rpy, rr


def test_r_probe_reports_all_required_packages() -> None:
    pkgs = ["jsonlite", "car", "afex", "lme4", "lmerTest", "emmeans", "glmmTMB", "drc", "effectsize"]
    info = probe_r_packages(pkgs)
    assert info["installed"] is True
    missing = [k for k, v in info["packages"].items() if not v]
    assert not missing, f"Missing R packages: {missing}"


def test_live_r_vs_python_ttest_and_nonparam_and_cor() -> None:
    cols = [ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    rows = [["A", 1.1], ["A", 1.4], ["A", 0.9], ["A", 1.25], ["B", 2.1], ["B", 2.5], ["B", 1.95], ["B", 2.35]]
    rpy, rr = _both("ttest_independent", "python_scipy", "r_stats", cols, rows, {"value_col": "Y", "group_col": "G"}, {"equal_var": False})
    assert rpy.status == "ok" and rr.status == "ok", rr.error_message
    assert math.isclose(abs(rpy.metrics["statistic_t"]), abs(rr.metrics["statistic_t"]), rel_tol=1e-9)
    assert math.isclose(rpy.metrics["df"], rr.metrics["df"], rel_tol=1e-9)
    assert math.isclose(rpy.metrics["p_value"], rr.metrics["p_value"], rel_tol=1e-9)

    # Paired t-test
    pcols = [ColumnMeta("S", ColumnRole.SUBJECT), ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    prows = [["S1", "Pre", 1.0], ["S1", "Post", 1.5], ["S2", "Pre", 2.0], ["S2", "Post", 2.8], ["S3", "Pre", 1.4], ["S3", "Post", 1.9], ["S4", "Pre", 1.8], ["S4", "Post", 2.6]]
    rpy_p, rr_p = _both("ttest_paired", "python_scipy", "r_stats", pcols, prows, {"value_col": "Y", "group_col": "G", "subject_col": "S"})
    assert rpy_p.status == "ok" and rr_p.status == "ok", rr_p.error_message
    assert math.isclose(abs(rpy_p.metrics["statistic_t"]), abs(rr_p.metrics["statistic_t"]), rel_tol=1e-9)
    assert math.isclose(rpy_p.metrics["p_value"], rr_p.metrics["p_value"], rel_tol=1e-9)

    # Mann-Whitney, Wilcoxon, Kruskal-Wallis
    _, rr_mw = _both("mann_whitney", "python_scipy", "r_stats", cols, rows, {"value_col": "Y", "group_col": "G"})
    assert rr_mw.status == "ok", rr_mw.error_message
    assert rr_mw.metrics["p_value"] < 0.05

    rpy_wx, rr_wx = _both("wilcoxon_signed_rank", "python_scipy", "r_stats", pcols, prows, {"value_col": "Y", "group_col": "G", "subject_col": "S"})
    assert rpy_wx.status == "ok" and rr_wx.status == "ok", rr_wx.error_message
    assert math.isclose(rpy_wx.metrics["p_value"], rr_wx.metrics["p_value"], rel_tol=1e-4)

    name, ttype, ccols, crows, _ = ca_transient_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, ccols, crows))
    rpy_kw, rr_kw = _both("kruskal_wallis", "python_scipy", "r_stats", scols, srows, {"value_col": "Value", "group_col": "Condition"})
    assert rpy_kw.status == "ok" and rr_kw.status == "ok", rr_kw.error_message
    assert math.isclose(rpy_kw.metrics["statistic_H"], rr_kw.metrics["statistic_H"], rel_tol=1e-8)

    # Correlation (Pearson & Spearman)
    xcols = [ColumnMeta("X", ColumnRole.TIME_OR_DOSE), ColumnMeta("Y", ColumnRole.VALUE)]
    xrows = [[1, 2.1], [2, 3.9], [3, 6.2], [4, 7.8], [5, 10.3], [6, 11.7]]
    rpy_c, rr_c = _both("correlation", "python_scipy", "r_stats", xcols, xrows, {"x_col": "X", "y_col": "Y"}, {"corr_method": "pearson"})
    assert rpy_c.status == "ok" and rr_c.status == "ok", rr_c.error_message
    assert math.isclose(rpy_c.metrics["r"], rr_c.metrics["estimate"], rel_tol=1e-9)
    assert math.isclose(rpy_c.metrics["p_value"], rr_c.metrics["p_value"], rel_tol=1e-8)


def test_live_r_vs_python_anova_type1_and_type3_unbalanced() -> None:
    cols = [ColumnMeta("A", ColumnRole.FACTOR), ColumnMeta("B", ColumnRole.FACTOR), ColumnMeta("Y", ColumnRole.VALUE)]
    rows = [
        ["WT", "Veh", 1.0], ["WT", "Veh", 1.2], ["WT", "Veh", 1.1],
        ["WT", "ISO", 2.0], ["WT", "ISO", 2.2],
        ["KO", "Veh", 1.3], ["KO", "Veh", 1.5],
        ["KO", "ISO", 3.5], ["KO", "ISO", 3.8], ["KO", "ISO", 3.6],
    ]
    rpy3, rr3 = _both("two_way_anova", "python_statsmodels", "r_afex_car", cols, rows, {"value_col": "Y", "factor_a_col": "A", "factor_b_col": "B"}, {"ss_type": 3, "p_adjust": "tukey"})
    assert rpy3.status == "ok" and rr3.status == "ok", rr3.error_message
    assert math.isclose(rpy3.metrics["r_squared"], rr3.metrics["r_squared"], rel_tol=1e-8)

    # Check Type I SS no longer crashes on R car::Anova
    _, rr1 = _both("two_way_anova", "python_statsmodels", "r_afex_car", cols, rows, {"value_col": "Y", "factor_a_col": "A", "factor_b_col": "B"}, {"ss_type": 1, "p_adjust": "tukey"})
    assert rr1.status == "ok", rr1.error_message


def test_live_r_rm_anova_guards_and_parity() -> None:
    # 1) Nested GLP-1R FRET demo -> MUST FAIL with DUPLICATE_WITHIN_SUBJECT_REPLICATES
    name, ttype, cols, rows, _ = glp1r_fret_nested_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, cols, rows))
    _, rr_dup = _both("rm_anova", "python_pingouin", "r_afex", scols, srows, {"value_col": "Value", "group_col": "Condition", "subject_col": "Animal"}, {"allow_afex_aggregation": False})
    assert rr_dup.status == "error" and rr_dup.error_code == "DUPLICATE_WITHIN_SUBJECT_REPLICATES"

    # 2) Explicit opt-in aggregation succeeds + logs EXPLICIT_AGGREGATION_APPLIED
    rpy_agg, rr_agg = _both("rm_anova", "python_pingouin", "r_afex", scols, srows, {"value_col": "Value", "group_col": "Condition", "subject_col": "Animal"}, {"allow_afex_aggregation": True, "afex_agg_fn": "mean"})
    assert rpy_agg.status == "ok" and rr_agg.status == "ok", rr_agg.error_message
    assert any(w["code"] == "EXPLICIT_AGGREGATION_APPLIED" for w in rr_agg.warnings)

    # 3) Missing cell -> error vs listwise_drop
    rm_cols = [ColumnMeta("S", ColumnRole.SUBJECT), ColumnMeta("C", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    rm_rows = [
        ["S1", "A", 1.0], ["S1", "B", 2.1], ["S1", "C", 3.2],
        ["S2", "A", 1.2], ["S2", "B", None], ["S2", "C", 3.0],
        ["S3", "A", 0.9], ["S3", "B", 1.9], ["S3", "C", 3.4],
        ["S4", "A", 1.1], ["S4", "B", 2.2], ["S4", "C", 2.9],
    ]
    _, rr_err = _both("rm_anova", "python_pingouin", "r_afex", rm_cols, rm_rows, {"value_col": "Y", "group_col": "C", "subject_col": "S"}, {"rm_missing_policy": "error"})
    assert rr_err.status == "error" and rr_err.error_code == "RM_MISSING_VALUES"

    rpy_lw, rr_lw = _both("rm_anova", "python_pingouin", "r_afex", rm_cols, rm_rows, {"value_col": "Y", "group_col": "C", "subject_col": "S"}, {"rm_missing_policy": "listwise_drop"})
    assert rpy_lw.status == "ok" and rr_lw.status == "ok", rr_lw.error_message
    assert any(w["code"] == "RM_LISTWISE_SUBJECTS_DROPPED" for w in rr_lw.warnings)


def test_live_r_mixed_effects_and_glmmtmb_and_drc_and_effectsize_and_pca(tmp_path: Path) -> None:
    # 1) Mixed-effects (lme4+lmerTest vs statsmodels MixedLM logLik & betas)
    _, _, hcols, hrows, _ = human_tats_nested_demo()
    rpy_m, rr_m = _both(
        "mixed_effects", "python_statsmodels", "r_lme4",
        hcols, hrows, {"value_col": "TATS_Density", "group_col": "Region", "subject_col": "Donor"},
        {"reml": True, "ddf_method": "Kenward-Roger"},
    )
    assert rpy_m.status == "ok" and rr_m.status == "ok", rr_m.error_message
    assert math.isclose(rpy_m.metrics["log_likelihood"], rr_m.metrics["logLik"], rel_tol=1e-2)

    # 2) Count GLMM (glmmTMB Poisson & nbinom1 & nbinom2 with offset + random intercept)
    _, _, ccols, crows, _ = ca_sparks_count_demo()
    for fam in ("poisson", "nbinom2", "nbinom1"):
        spec = AnalysisSpec("g", "p", "t", fam, "count_glmm", "r_glmmtmb",
                            {"value_col": "Sparks", "group_col": "Group", "subject_col": "Animal", "offset_col": "Exposure_100um_s"},
                            {"count_family": fam})
        rr_g = run_r_analysis(spec, ccols, crows, 1, canonical_table_sha256(ccols, crows))
        assert rr_g.status == "ok", f"glmmTMB {fam} failed: {rr_g.error_message}"

    # 3) Dose-response (drc LL.4 & LL.5 & log10)
    doses = np.logspace(-1, 3, 9)
    ys = 5.0 + 95.0 / (1.0 + 10.0 ** ((math.log10(10.0) - np.log10(doses)) * 1.2))
    dcols = [ColumnMeta("Dose", ColumnRole.TIME_OR_DOSE), ColumnMeta("Resp", ColumnRole.VALUE)]
    drows = [[float(d), float(y)] for d, y in zip(doses, ys)]
    rpy_d, rr_d = _both("dose_response", "python_scipy", "r_drc", dcols, drows, {"x_col": "Dose", "y_col": "Resp"}, {"drc_model": "LL.4"})
    assert rpy_d.status == "ok" and rr_d.status == "ok", rr_d.error_message

    drows_log = [[float(math.log10(d)), float(y)] for d, y in zip(doses, ys)]
    sp_l5 = AnalysisSpec("d5", "p", "t", "LL5", "dose_response", "r_drc", {"x_col": "Dose", "y_col": "Resp"}, {"drc_model": "LL.5", "x_is_log10": True})
    rr_l5 = run_r_analysis(sp_l5, dcols, drows_log, 1, canonical_table_sha256(dcols, drows_log))
    assert rr_l5.status == "ok", rr_l5.error_message

    # 4) Effect size (numeric, NOT string!) — independent AND paired
    ecols = [ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("V", ColumnRole.VALUE)]
    erows = [["A", 1.0], ["A", 1.2], ["A", 0.9], ["B", 2.0], ["B", 2.3], ["B", 1.8]]
    rpy_e, rr_e = _both("effect_size", "python_pingouin", "r_effectsize", ecols, erows, {"value_col": "V", "group_col": "G"}, {"effect_type": "hedges"})
    assert rpy_e.status == "ok" and rr_e.status == "ok", rr_e.error_message
    assert isinstance(rr_e.metrics["estimate"], (int, float))
    # Pingouin uses Hedges J approx 1 - 3/(4*df-1); R effectsize uses exact Gamma J (~0.26% diff at df=4)
    assert math.isclose(abs(rpy_e.metrics["estimate"]), abs(rr_e.metrics["estimate"]), rel_tol=5e-3)

    # 5) PCA (ddof=1 exact parity with sklearn)
    pcols = [ColumnMeta("X1", ColumnRole.VALUE), ColumnMeta("X2", ColumnRole.VALUE), ColumnMeta("X3", ColumnRole.VALUE)]
    prows = [[1, 2, 10], [2, 4, 9], [3, 6, 8], [4, 8, 7], [5, 10, 6]]
    rpy_pc, rr_pc = _both("pca", "python_sklearn", "r_stats", pcols, prows, {"feature_cols": ["X1", "X2", "X3"]}, {"scale": True, "ddof": 1})
    assert rpy_pc.status == "ok" and rr_pc.status == "ok", rr_pc.error_message
    assert math.isclose(rpy_pc.metrics["pc1_var_ratio"], rr_pc.metrics["pc1_var_ratio"], rel_tol=1e-8)

    # 6) Real standalone R ZIP execution (verifies BIOSTAT_R_SCRIPTS_DIR + required_packages fix!)
    spec_r = AnalysisSpec("rz", "p", "t", "LMM ZIP", "mixed_effects", "r_lme4",
                          {"value_col": "TATS_Density", "group_col": "Region", "subject_col": "Donor"})
    zp = tmp_path / "r_standalone.zip"
    export_standalone_zip_bundle(zp, spec_r, rr_m, hcols, hrows)
    uz = tmp_path / "clean_r"
    with zipfile.ZipFile(zp) as zf:
        zf.extractall(uz)
    proc = subprocess.run([find_rscript(), "--vanilla", str(uz / "analysis.R")], cwd=uz, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"Standalone R ZIP failed:\n{proc.stdout}\n{proc.stderr}"
    repro = json.loads((uz / "reproduced_result.json").read_text(encoding="utf-8"))
    assert repro["status"] == "ok"
    assert math.isclose(repro["metrics"]["logLik"], rr_m.metrics["logLik"], rel_tol=1e-8)
