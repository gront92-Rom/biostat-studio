"""End-to-end isolated Python subprocess worker tests & analytical accuracy checks."""

from __future__ import annotations

import math

import numpy as np
import pytest

from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import AnalysisSpec, ColumnMeta, ColumnRole, TableData, TableType
from biostat_studio.core.provenance import canonical_table_sha256
from biostat_studio.validation.reference_cases import (
    ca_sparks_count_demo,
    ca_transient_demo,
    glp1r_fret_nested_demo,
    human_tats_nested_demo,
)
from biostat_studio.workers.python_runner import run_python_analysis


def _run(method_id: str, engine_id: str, cols, rows, roles, options=None):
    spec = AnalysisSpec(
        analysis_id="anl_test",
        project_id="prj_test",
        table_id="tbl_test",
        name=method_id,
        method_id=method_id,
        engine_id=engine_id,
        role_mapping=roles,
        options=options or {},
    )
    sha = canonical_table_sha256(cols, rows)
    return run_python_analysis(spec, cols, rows, table_revision=1, input_sha256=sha)


def test_welch_ttest_and_nonparametric_exact_values() -> None:
    cols = [ColumnMeta("Group", ColumnRole.GROUP), ColumnMeta("Value", ColumnRole.VALUE)]
    rows = [
        ["Ctrl", 1.0], ["Ctrl", 1.2], ["Ctrl", 0.9], ["Ctrl", 1.1], ["Ctrl", None],
        ["Drug", 2.0], ["Drug", 2.3], ["Drug", 1.9], ["Drug", 2.2],
    ]
    res = _run("ttest_independent", "python_scipy", cols, rows, {"value_col": "Value", "group_col": "Group"})
    assert res.status == "ok", res.error_message
    assert res.metrics["equal_var"] is False
    assert res.metrics["n_missing"] == 1
    assert res.metrics["p_value"] < 0.001
    assert len(res.assumptions) >= 3  # Shapiro x2 + Levene advisory
    assert "scipy" in res.package_versions
    assert "analysis.py" not in res.generated_script or "execute_analysis" in res.generated_script

    mw = _run("mann_whitney", "python_scipy", cols, rows, {"value_col": "Value", "group_col": "Group"})
    assert mw.status == "ok"
    assert mw.metrics["p_value"] < 0.05


def test_one_way_anova_type3_on_ca_transient_demo() -> None:
    name, ttype, cols, rows, _ = ca_transient_demo()
    scols, srows = spreadsheet_to_structured(TableData("t1", "p1", name, ttype, cols, rows))
    res = _run(
        "one_way_anova",
        "python_statsmodels",
        scols,
        srows,
        {"value_col": "Value", "group_col": "Condition"},
        {"ss_type": 3, "p_adjust": "tukey"},
    )
    assert res.status == "ok", res.error_message
    assert res.metrics["ss_type"] == 3
    assert res.metrics["r_squared"] > 0.95
    assert res.metrics["n_missing"] == 1
    assert any("Post-hoc" in t["title"] for t in res.summary_tables)


def test_two_way_anova_unbalanced_type3() -> None:
    cols = [
        ColumnMeta("Genotype", ColumnRole.FACTOR),
        ColumnMeta("Drug", ColumnRole.FACTOR),
        ColumnMeta("Value", ColumnRole.VALUE),
    ]
    rows = [
        ["WT", "Veh", 1.0], ["WT", "Veh", 1.2], ["WT", "Veh", 1.1],
        ["WT", "ISO", 2.0], ["WT", "ISO", 2.1],
        ["KO", "Veh", 1.3], ["KO", "Veh", 1.4],
        ["KO", "ISO", 3.5], ["KO", "ISO", 3.7], ["KO", "ISO", 3.6],
    ]
    res = _run(
        "two_way_anova",
        "python_statsmodels",
        cols,
        rows,
        {"value_col": "Value", "factor_a_col": "Genotype", "factor_b_col": "Drug"},
    )
    assert res.status == "ok", res.error_message
    assert res.metrics["ss_type"] == 3
    terms = [r["term"] for r in res.metrics["anova_terms"]]
    assert any(":" in t for t in terms)  # interaction term present


def test_rm_anova_blocks_silent_aggregation_and_missing_switch() -> None:
    # 1) Nested GLP-1R FRET demo has 3 cells per (Animal, Condition) -> MUST FAIL loudly!
    name, ttype, cols, rows, _ = glp1r_fret_nested_demo()
    scols, srows = spreadsheet_to_structured(TableData("t1", "p1", name, ttype, cols, rows))
    res_dup = _run(
        "rm_anova",
        "python_pingouin",
        scols,
        srows,
        {"value_col": "Value", "group_col": "Condition", "subject_col": "Animal"},
        {"allow_afex_aggregation": False},
    )
    assert res_dup.status == "error"
    assert res_dup.error_code == "DUPLICATE_WITHIN_SUBJECT_REPLICATES"

    # 2) Explicit opt-in aggregation succeeds AND logs EXPLICIT_AGGREGATION_APPLIED warning
    res_agg = _run(
        "rm_anova",
        "python_pingouin",
        scols,
        srows,
        {"value_col": "Value", "group_col": "Condition", "subject_col": "Animal"},
        {"allow_afex_aggregation": True, "afex_agg_fn": "mean"},
    )
    assert res_agg.status == "ok", res_agg.error_message
    assert any(w["code"] == "EXPLICIT_AGGREGATION_APPLIED" for w in res_agg.warnings)
    assert "Explicit aggregation" in res_agg.methods_text_en

    # 3) Missing cell in RM-ANOVA fails loudly instead of silently switching to mixed-effects
    rm_cols = [ColumnMeta("Subj", ColumnRole.SUBJECT), ColumnMeta("Cond", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    rm_rows = [
        ["S1", "A", 1.0], ["S1", "B", 2.0],
        ["S2", "A", 1.1], ["S2", "B", None],
        ["S3", "A", 0.9], ["S3", "B", 2.1],
    ]
    res_miss = _run(
        "rm_anova",
        "python_pingouin",
        rm_cols,
        rm_rows,
        {"value_col": "Y", "group_col": "Cond", "subject_col": "Subj"},
        {"rm_missing_policy": "error"},
    )
    assert res_miss.status == "error"
    assert res_miss.error_code == "RM_MISSING_VALUES"


def test_mixed_effects_emits_wald_z_caution_and_count_glm_offset() -> None:
    _, _, hcols, hrows, _ = human_tats_nested_demo()
    lmm = _run(
        "mixed_effects",
        "python_statsmodels",
        hcols,
        hrows,
        {"value_col": "TATS_Density", "group_col": "Region", "subject_col": "Donor"},
    )
    assert lmm.status == "ok", lmm.error_message
    assert any(w["code"] == "WALD_Z_SMALL_N_CAUTION" for w in lmm.warnings)

    _, _, ccols, crows, _ = ca_sparks_count_demo()
    cnt = _run(
        "count_glmm",
        "python_statsmodels",
        ccols,
        crows,
        {"value_col": "Sparks", "group_col": "Group", "subject_col": "Animal", "offset_col": "Exposure_100um_s"},
        {"count_family": "poisson"},
    )
    assert cnt.status == "ok", cnt.error_message
    assert cnt.metrics["n_zeros"] == 1
    assert any(w["code"] == "PSEUDOREPLICATION_WARNING" for w in cnt.warnings)


def test_dose_response_exp_decay_effect_size_and_pca() -> None:
    # Exact synthetic 4PL with known EC50 = 10.0 nM
    doses = np.logspace(-1, 3, 9)
    true_ec50 = 10.0
    ys = 5.0 + (95.0) / (1.0 + 10.0 ** ((math.log10(true_ec50) - np.log10(doses)) * 1.2))
    dr_cols = [ColumnMeta("Dose", ColumnRole.TIME_OR_DOSE), ColumnMeta("Resp", ColumnRole.VALUE)]
    dr_rows = [[float(d), float(y)] for d, y in zip(doses, ys)]
    dr = _run("dose_response", "python_scipy", dr_cols, dr_rows, {"x_col": "Dose", "y_col": "Resp"})
    assert dr.status == "ok", dr.error_message
    assert abs(dr.metrics["EC50"] - true_ec50) < 1e-4

    # Exact exponential decay half-life = ln(2) / 0.5
    ts = np.linspace(0, 10, 12)
    ey = 2.0 + 8.0 * np.exp(-0.5 * ts)
    erows = [[float(t), float(v)] for t, v in zip(ts, ey)]
    nl = _run("nonlinear_regression", "python_scipy", dr_cols, erows, {"x_col": "Dose", "y_col": "Resp"}, {"model_name": "exp_decay"})
    assert nl.status == "ok", nl.error_message
    assert abs(nl.metrics["half_life"] - (math.log(2.0) / 0.5)) < 1e-4

    # Effect size (Hedges' g)
    ecols = [ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("V", ColumnRole.VALUE)]
    er = [["A", 1.0], ["A", 1.1], ["A", 0.9], ["B", 2.0], ["B", 2.2], ["B", 1.8]]
    es = _run("effect_size", "python_pingouin", ecols, er, {"value_col": "V", "group_col": "G"}, {"effect_type": "hedges"})
    assert es.status == "ok", es.error_message
    assert es.metrics["estimate"] < -3.0

    # PCA with explicit ddof=1 (matches R prcomp)
    pcols = [ColumnMeta("X1", ColumnRole.VALUE), ColumnMeta("X2", ColumnRole.VALUE), ColumnMeta("X3", ColumnRole.VALUE)]
    prows = [[1, 2, 10], [2, 4, 9], [3, 6, 8], [4, 8, 7], [5, 10, 6]]
    pca = _run("pca", "python_sklearn", pcols, prows, {"feature_cols": ["X1", "X2", "X3"]}, {"scale": True, "ddof": 1})
    assert pca.status == "ok", pca.error_message
    assert pca.metrics["ddof"] == 1
    assert pca.metrics["pc1_var_ratio"] > 0.99
