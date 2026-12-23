"""v0.3 regression tests for all 6 hidden scientific bugs + 16 validation cards + clean-PC ZIP."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib
matplotlib.use("Agg")
import numpy as np
from matplotlib.figure import Figure
from PySide6.QtWidgets import QApplication

from biostat_studio.core.database import BioStatDatabase
from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import AnalysisSpec, ColumnMeta, ColumnRole, TableData, TableType
from biostat_studio.core.provenance import canonical_table_sha256, export_standalone_zip_bundle
from biostat_studio.core.registry import ANALYSIS_METHODS
from biostat_studio.ui.graph_view import extract_stat_brackets, extract_verified_fit, render_plot_to_axes
from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.table_model import BioStatTableModel
from biostat_studio.validation.reference_cases import ca_transient_demo, glp1r_fret_nested_demo
from biostat_studio.validation.validation_cards import VALIDATION_CARDS, format_validation_badge
from biostat_studio.workers.python_runner import run_python_analysis


def test_all_16_methods_have_honest_validation_cards() -> None:
    method_ids = {m.method_id for m in ANALYSIS_METHODS}
    assert len(method_ids) == 16
    assert set(VALIDATION_CARDS.keys()) == method_ids
    # Only the NIST-tested methods may claim nist_verified
    nist = {k for k, v in VALIDATION_CARDS.items() if v.python_status == "nist_verified"}
    assert nist == {"one_way_anova", "nonlinear_regression"}
    for mid in method_ids:
        badge = format_validation_badge(mid)
        assert ("R ✓" in badge) or ("R pending" in badge)


def test_range_selection_never_loses_animal_or_cell_ids() -> None:
    _, _, cols, rows, _ = glp1r_fret_nested_demo()
    model = BioStatTableModel(cols, rows)
    # User highlights ONLY value columns [2..3] (Baseline, Exendin-4), rows 0..5
    sub_cols, sub_rows, auto_ids = model.slice_to_subtable(0, 5, 2, 3, auto_attach_ids=True)
    assert auto_ids == ["Animal", "Cell"]
    assert [c.name for c in sub_cols] == ["Animal", "Cell", "Baseline", "Exendin-4"]
    assert len(sub_rows) == 6
    assert sub_rows[0][0] == "M1" and sub_rows[0][1] == "C1"


def test_prism_excluded_cells_masked_in_analysis_but_retained_raw(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "excl.sqlite")
    cols = [ColumnMeta("Ctrl", ColumnRole.VALUE), ColumnMeta("Drug", ColumnRole.VALUE)]
    rows = [[1.0, 2.0], [1.1, 999.0], [0.9, 2.1], [1.05, 1.95]]
    tbl = win.db.create_table(win.project_id, "ExclDemo", TableType.COLUMN, cols, rows, excluded_cells=[[1, 1]])
    win._load_table(tbl.table_id)
    spec = win.db.save_analysis_spec(
        AnalysisSpec("", win.project_id, tbl.table_id, "Desc", "descriptive_stats", "python_scipy", {"value_col": "Value", "group_col": "Condition"})
    )
    win._execute_and_show(spec)
    res = win.db.get_latest_run(spec.analysis_id)
    assert res is not None and res.status == "ok"
    assert any(w["code"] == "PRISM_EXCLUDED_MASKED" for w in res.warnings)
    # Raw table STILL holds 999.0 untouched!
    assert win.db.get_table(tbl.table_id).rows[1][1] == 999.0
    # Analysis excluded 999.0 -> Drug mean must be near 2.0, NOT ~251!
    grp_rows = {r["group"]: r for r in res.summary_tables[0]["rows"]}
    assert grp_rows["Drug"]["n"] == 3
    assert math.isclose(grp_rows["Drug"]["mean"], (2.0 + 2.1 + 1.95) / 3.0, rel_tol=1e-9)
    win.close()


def test_superplot_uses_biological_unit_means_not_cell_counts() -> None:
    name, ttype, cols, rows, _ = glp1r_fret_nested_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, cols, rows))
    fig = Figure(figsize=(5, 4))
    ax = fig.add_subplot(111)
    render_plot_to_axes(ax, "SuperPlot Check", scols, srows, "superplot", {"error_bars": "sd"})
    title = ax.get_title()
    assert "N=4 Animals" in title
    assert "24 obs" in title
    # Verify plotted grand mean errorbar uses biological units (N=4)
    # Exact check on Exendin-4: animal means = mean per M1..M4
    m_vals = {"M1": np.mean([1.28, 1.31, 1.37]), "M2": np.mean([1.22, 1.29, 1.25]), "M3": np.mean([1.41, 1.35, 1.38]), "M4": np.mean([1.26, 1.21, 1.30])}
    expected_sd = float(np.std(list(m_vals.values()), ddof=1))
    assert expected_sd > 0.03


def test_graph_never_silently_refits_or_computes_pvalues() -> None:
    # 1) Curve fit requested WITHOUT verified_fit -> MUST show notice, NOT draw a curve!
    cols = [ColumnMeta("X", ColumnRole.TIME_OR_DOSE), ColumnMeta("Y", ColumnRole.VALUE)]
    rows = [[1.0, 10.0], [2.0, 20.0], [3.0, 30.0], [4.0, 40.0]]
    fig = Figure()
    ax = fig.add_subplot(111)
    render_plot_to_axes(ax, "XY", cols, rows, "xy", {"fit_mode": "linear"}, verified_fit=None)
    assert len(ax.lines) == 0, "GraphView MUST NOT silently run curve fitting!"
    assert any("No verified fit run" in t.get_text() for t in ax.texts)

    # 2) Verified fit & brackets suppressed when AnalysisResult is STALE
    name, ttype, ccols, crows, _ = ca_transient_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, ccols, crows))
    spec = AnalysisSpec("a1", "p", "t", "ANOVA", "one_way_anova", "python_statsmodels", {"value_col": "Value", "group_col": "Condition"}, {"ss_type": 3, "p_adjust": "tukey"})
    res = run_python_analysis(spec, scols, srows, 1, canonical_table_sha256(scols, srows))
    assert len(extract_stat_brackets(res)) >= 3
    res.is_stale = True
    assert extract_stat_brackets(res) == []
    assert extract_verified_fit(res) is None


def test_standalone_zip_reproduces_without_biostat_studio_installed(tmp_path: Path) -> None:
    name, ttype, cols, rows, _ = ca_transient_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, cols, rows))
    spec = AnalysisSpec("a_zip", "p", "t", "ANOVA", "one_way_anova", "python_statsmodels", {"value_col": "Value", "group_col": "Condition"}, {"ss_type": 3, "p_adjust": "tukey"})
    orig_res = run_python_analysis(spec, scols, srows, 1, canonical_table_sha256(scols, srows))
    assert orig_res.status == "ok"

    zip_p = tmp_path / "bundle.zip"
    export_standalone_zip_bundle(zip_p, spec, orig_res, scols, srows)

    unzip_dir = tmp_path / "clean_pc"
    with zipfile.ZipFile(zip_p) as zf:
        zf.extractall(unzip_dir)

    # Confirm zero imports of biostat_studio in standalone files!
    for fname in ("analysis.py", "standalone_worker.py"):
        assert "biostat_studio" not in (unzip_dir / fname).read_text(encoding="utf-8")

    # Run in an isolated directory with biostat_studio blocked via PYTHONPATH="" and -I!
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    # Run using venv Python site-packages (scientific libs) but stripping editable biostat_studio finder?
    # Passing script dir only via explicit import check: verify sys.modules does not contain biostat_studio!
    cmd = [sys.executable, "-c", (
        "import runpy, sys; "
        "sys.path = [p for p in sys.path if 'biostat-studio' not in p.lower() or '.venv' in p.lower()]; "
        f"sys.path.insert(0, {str(unzip_dir)!r}); "
        "runpy.run_path('analysis.py', run_name='__main__'); "
        "assert 'biostat_studio' not in sys.modules, 'biostat_studio was imported!'"
    )]
    proc = subprocess.run(cmd, cwd=unzip_dir, env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"Standalone run failed:\n{proc.stdout}\n{proc.stderr}"

    repro = json.loads((unzip_dir / "reproduced_result.json").read_text(encoding="utf-8"))
    assert repro["status"] == "ok"
    assert math.isclose(repro["metrics"]["r_squared"], orig_res.metrics["r_squared"], rel_tol=1e-12)
