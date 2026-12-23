"""Regression tests locking in every P0/P1 fix from independent ZCode / OpenCode audits."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from biostat_studio.core.config import get_r_scripts_dir
from biostat_studio.core.models import AnalysisResult, AnalysisSpec, ColumnMeta, ColumnRole
from biostat_studio.core.provenance import build_standalone_python_worker_source
from biostat_studio.ui.graph_view import extract_verified_fit
from biostat_studio.ui.table_model import BioStatTableModel
from biostat_studio.workers.python_runner import run_python_analysis


def test_requirements_lock_has_no_absolute_developer_path() -> None:
    lock = Path(__file__).resolve().parents[1] / "requirements.lock"
    txt = lock.read_text(encoding="utf-8")
    assert "file:///" not in txt
    assert "C:\\Users\\MiCAM" not in txt
    assert "scipy==" in txt


def test_excluded_cells_remap_on_structural_edits_and_undo() -> None:
    app = QApplication.instance() or QApplication([])
    cols = [ColumnMeta("A"), ColumnMeta("B"), ColumnMeta("C")]
    rows = [[1, 2, 3], [4, 5, 6], [7, 8, 9]]
    model = BioStatTableModel(cols, rows)
    model.set_excluded_cells([[1, 2]])  # value=6 at (1, 2)

    # Insert row above -> (1, 2) shifts to (2, 2)
    model.insert_empty_row(0)
    assert model.get_excluded_cells() == [[2, 2]]
    assert model.get_raw_value(2, 2) == 6

    # Insert col at 0 -> (2, 2) shifts to (2, 3)
    model.insert_empty_column(0)
    assert model.get_excluded_cells() == [[2, 3]]
    assert model.get_raw_value(2, 3) == 6

    # Delete col 0 -> shifts back to (2, 2)
    model.delete_column(0)
    assert model.get_excluded_cells() == [[2, 2]]

    # Undo restores previous excluded flag coordinates
    model.undo_stack.undo()
    assert model.get_excluded_cells() == [[2, 3]]

    # Delete row 2 (the excluded row) -> flag removed cleanly
    model.delete_row(2)
    assert model.get_excluded_cells() == []


def test_bulk_paste_undo_emits_data_changed() -> None:
    app = QApplication.instance() or QApplication([])
    model = BioStatTableModel([ColumnMeta("A")], [[1.0], [2.0]])
    emitted: list[int] = []
    model.dataChanged.connect(lambda *_args: emitted.append(1))
    model.apply_paste(0, 0, [[99.0]])
    emitted.clear()
    model.undo_stack.undo()
    assert len(emitted) >= 1
    assert model.get_raw_value(0, 0) == 1.0


def test_python_dose_response_refuses_ll5_instead_of_silent_ll4() -> None:
    cols = [ColumnMeta("X", ColumnRole.TIME_OR_DOSE), ColumnMeta("Y", ColumnRole.VALUE)]
    rows = [[0.1, 1.0], [1.0, 5.0], [10.0, 50.0], [100.0, 95.0], [1000.0, 99.0]]
    spec = AnalysisSpec(
        "ll5", "p", "t", "LL.5", "dose_response", "python_scipy",
        {"x_col": "X", "y_col": "Y"}, {"drc_model": "LL.5"},
    )
    res = run_python_analysis(spec, cols, rows, 1, "sha_ll5")
    assert res.status == "error"
    assert res.error_code == "UNSUPPORTED_MODEL"


def test_extract_verified_fit_normalizes_r_drc_and_nls_keys() -> None:
    r_drc = AnalysisResult(
        run_id="r1", analysis_id="a1", table_id="t1", table_revision=1, input_sha256="x",
        status="ok", engine_id="r_drc", engine_version="R 4.6", method_id="dose_response",
        timestamp_utc="2026-12-23T00:00:00Z", duration_ms=10.0,
        summary_tables=[{
            "title": "drc::drm (LL.4)",
            "rows": [
                {"param": "b:(Intercept)", "Estimate": -1.2},
                {"param": "c:(Intercept)", "Estimate": 5.0},
                {"param": "d:(Intercept)", "Estimate": 100.0},
                {"param": "e:(Intercept)", "Estimate": 10.0},
            ],
        }],
    )
    fit = extract_verified_fit(r_drc)
    assert fit is not None
    assert fit["params"]["bottom"] == 5.0
    assert fit["params"]["top"] == 100.0
    assert abs(fit["params"]["hill_slope"] - 1.2) < 1e-9
    assert abs(fit["params"]["log10_EC50"] - 1.0) < 1e-9

    r_nls = AnalysisResult(
        run_id="r2", analysis_id="a2", table_id="t1", table_revision=1, input_sha256="x",
        status="ok", engine_id="r_stats", engine_version="R 4.6", method_id="nonlinear_regression",
        timestamp_utc="2026-12-23T00:00:00Z", duration_ms=10.0,
        summary_tables=[{
            "title": "R stats::nls (exp_decay)",
            "rows": [
                {"param": "y0", "Estimate": 10.0},
                {"param": "plateau", "Estimate": 2.0},
                {"param": "k", "Estimate": 0.5},
            ],
        }],
    )
    nfit = extract_verified_fit(r_nls)
    assert nfit is not None and nfit["params"]["Y0"] == 10.0 and nfit["params"]["K"] == 0.5


def test_r_script_audit_fixes_present() -> None:
    sdir = get_r_scripts_dir()
    runner = (sdir / "runner.R").read_text(encoding="utf-8")
    core = (sdir / "methods_core.R").read_text(encoding="utf-8")
    bio = (sdir / "methods_bio.R").read_text(encoding="utf-8")

    assert "digits = I(15)" in runner
    assert "stats::anova(fit)" in core
    assert "RM_LISTWISE_SUBJECTS_DROPPED" in core
    assert "conf.int = FALSE" in core
    assert "UNSUPPORTED_MODEL" in bio
    assert "curveid = g" in bio
    assert "grep(\"^(Cohens_d|Hedges_g)$\"" in bio
    assert "paired = TRUE" in bio


def test_standalone_worker_has_zero_biostat_imports() -> None:
    src = build_standalone_python_worker_source()
    assert "biostat_studio" not in src


def test_opencode_audit_fixes_python_and_r_zip(tmp_path: Path) -> None:
    import json, zipfile
    from biostat_studio.core.provenance import export_standalone_zip_bundle

    # 1) nbinom1 refused explicitly in Python GLM
    ccols = [ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    crows = [["A", 1], ["A", 2], ["B", 4], ["B", 5]]
    sp_nb1 = AnalysisSpec("nb1", "p", "t", "NB1", "count_glmm", "python_statsmodels", {"group_col": "G", "value_col": "Y"}, {"count_family": "nbinom1"})
    assert run_python_analysis(sp_nb1, ccols, crows, 1, "s").error_code == "UNSUPPORTED_MODEL"

    # 2) grouped dose_response refused in Python (no silent pooling)
    dcols = [ColumnMeta("X", ColumnRole.TIME_OR_DOSE), ColumnMeta("Y", ColumnRole.VALUE), ColumnMeta("G", ColumnRole.GROUP)]
    drows = [[1, 10, "A"], [10, 50, "A"], [1, 20, "B"], [10, 80, "B"]]
    sp_dr = AnalysisSpec("drg", "p", "t", "DRG", "dose_response", "python_scipy", {"x_col": "X", "y_col": "Y", "group_col": "G"}, {"drc_model": "LL.4"})
    assert run_python_analysis(sp_dr, dcols, drows, 1, "s").error_code == "UNSUPPORTED_MODEL"

    # 3) paired effect_size without subject_col rejected explicitly
    sp_es = AnalysisSpec("es", "p", "t", "ES", "effect_size", "python_pingouin", {"group_col": "G", "value_col": "Y"}, {"paired": True})
    assert run_python_analysis(sp_es, ccols, crows, 1, "s").error_code == "INVALID_OPTIONS"

    # 4) R standalone ZIP injects BIOSTAT_R_SCRIPTS_DIR and required_packages
    r_spec = AnalysisSpec("rm", "p", "t", "LMM", "mixed_effects", "r_lme4", {"group_col": "G", "value_col": "Y", "subject_col": "S"})
    r_res = AnalysisResult(
        "rr1", "rm", "t", 1, "sha", "ok", "r_lme4", "R 4.6", "mixed_effects",
        "2026-12-23T00:00:00Z", 5.0, generated_script_lang="r",
    )
    zp = tmp_path / "r_bundle.zip"
    export_standalone_zip_bundle(zp, r_spec, r_res, ccols, crows)
    with zipfile.ZipFile(zp) as zf:
        spec_out = json.loads(zf.read("spec.json").decode("utf-8"))
        script_out = zf.read("analysis.R").decode("utf-8")
        assert "lme4" in spec_out["required_packages"]
        assert "BIOSTAT_R_SCRIPTS_DIR" in script_out
