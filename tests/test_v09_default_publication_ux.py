"""v0.9 out-of-the-box publication UX & true WYSIWYG physical canvas tests.

Verifies that creating a graph with ZERO manual tweaks produces a publication-ready
figure (exact 90×62 mm physical canvas locked across window resize, smart units/labels,
smart plot type, auto log-X for dose-response, auto verified brackets, and QC Audit PASS).

Uses exclusively isolated tmp_path SQLite databases; never touches ~/.biostat_studio.
"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and Path(r"C:\Windows\Fonts").is_dir():
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import matplotlib
matplotlib.use("Agg")
from PySide6.QtWidgets import QApplication

from biostat_studio.api import BioStatService
from biostat_studio.core.models import AnalysisSpec, ColumnMeta, ColumnRole, TableType
from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.plot_engine import infer_col_label_and_unit
from biostat_studio.validation.reference_cases import (
    ca_sparks_count_demo,
    ca_transient_demo,
    ct_motion_rm_demo,
)


def test_infer_col_label_and_unit_scientific_suffixes() -> None:
    assert infer_col_label_and_unit("Dose_nM") == ("Dose", "nM")
    assert infer_col_label_and_unit("Tau_ms") == ("Tau", "ms")
    assert infer_col_label_and_unit("Response_pct") == ("Response", "%")
    assert infer_col_label_and_unit("Peak_dF_F0") == ("Peak", "ΔF/F₀")
    assert infer_col_label_and_unit("dF_F0") == ("Fluorescence", "ΔF/F₀")
    assert infer_col_label_and_unit("dR_R0") == ("FRET ratio", "ΔR/R₀")
    assert infer_col_label_and_unit("Atrial_strain") == ("Atrial strain", "")


def test_wysiwyg_physical_canvas_locked_across_window_resize(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "wysiwyg.sqlite")
    win.resize(1360, 860)
    win.show()
    app.processEvents()

    # Create graph on CT atrial motion demo with zero manual edits
    ct_name, ct_t, ct_c, ct_r, _ = ct_motion_rm_demo()
    tbl = win.db.create_table(win.project_id, ct_name, ct_t, ct_c, ct_r)
    win._load_table(tbl.table_id)
    win._create_graph_from_active()
    app.processEvents()

    assert win.graph_view.fig.canvas is win.graph_view.canvas
    w_in, h_in = win.graph_view.fig.get_size_inches()
    assert abs(w_in - 90.0 / 25.4) < 0.02
    assert abs(h_in - 62.0 / 25.4) < 0.02

    # Resize main window dramatically -> physical figure size AND canvas aspect stay locked!
    win.resize(1680, 1020)
    app.processEvents()
    w2, h2 = win.graph_view.fig.get_size_inches()
    assert abs(w2 - 90.0 / 25.4) < 0.02, f"Width drifted to {w2 * 25.4:.2f} mm"
    assert abs(h2 - 62.0 / 25.4) < 0.02, f"Height drifted to {h2 * 25.4:.2f} mm"
    ratio = win.graph_view.canvas.width() / max(1, win.graph_view.canvas.height())
    assert abs(ratio - (90.0 / 62.0)) < 0.04, f"Aspect drifted to {ratio:.3f}"
    win.close()


def test_zero_tweak_default_graph_creation_across_archetypes(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "defaults_ux.sqlite"
    win = MainWindow(db_path=db_path)
    win.resize(1360, 860)
    win.show()
    app.processEvents()

    # 1. Wide table (Ca2+ transients): Y-label derived from table title (NOT "Value"!), QC PASS
    ca_name, ca_t, ca_c, ca_r, _ = ca_transient_demo()
    t_ca = win.db.create_table(win.project_id, ca_name, ca_t, ca_c, ca_r)
    win._load_table(t_ca.table_id)
    win._create_graph_from_active()
    app.processEvents()
    ax_ca = win.graph_view.fig.axes[0]
    assert ax_ca.get_ylabel().strip().lower() != "value"
    assert "transients" in ax_ca.get_ylabel().lower()
    aud_ca = win.graph_view.run_qc_audit()
    assert aud_ca["overall_status"] == "pass", aud_ca["checks"]
    assert win.db.get_graph(win._active_graph_id).options["preset"] == "journal_90mm"

    # 2. Count + Offset table (Ca sparks): auto-picks spark_rate, retains 0-cell, QC PASS
    sp_name, sp_t, sp_c, sp_r, _ = ca_sparks_count_demo()
    t_sp = win.db.create_table(win.project_id, sp_name, sp_t, sp_c, sp_r)
    win._load_table(t_sp.table_id)
    win._create_graph_from_active()
    app.processEvents()
    assert win.graph_view.current_plot_type() == "spark_rate"
    assert "spark rate" in win.graph_view.fig.axes[0].get_ylabel().lower()
    assert win.graph_view._last_report is not None and win.graph_view._last_report.metadata["n_zero_cells"] == 1
    aud_sp = win.graph_view.run_qc_audit()
    assert aud_sp["overall_status"] == "pass", aud_sp["checks"]

    # 3. Wide-range dose-response XY: auto log-X, auto "Dose (nM)" & "Response (%)", QC PASS
    dr_cols = [
        ColumnMeta("Dose_nM", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Response_pct", ColumnRole.VALUE),
    ]
    dr_rows = [[0.01, 10.0], [0.1, 22.0], [1.0, 52.0], [10.0, 81.0], [100.0, 92.0]]
    t_dr = win.db.create_table(win.project_id, "Dose curve", TableType.XY, dr_cols, dr_rows)
    win._load_table(t_dr.table_id)
    win._create_graph_from_active()
    app.processEvents()
    assert win.graph_view.current_plot_type() == "xy"
    assert win.graph_view.logx_chk.isChecked() is True
    ax_dr = win.graph_view.fig.axes[0]
    assert ax_dr.get_xlabel() == "Dose (nM)"
    assert ax_dr.get_ylabel() == "Response (%)"
    aud_dr = win.graph_view.run_qc_audit()
    assert aud_dr["overall_status"] == "pass", aud_dr["checks"]

    # 4. Existing verified ANOVA run -> Create graph auto-enables brackets!
    spec = win.db.save_analysis_spec(
        AnalysisSpec("", win.project_id, t_ca.table_id, "ANOVA", "one_way_anova", "python_statsmodels", {"value_col": "Value", "group_col": "Condition"}, {"ss_type": 3, "p_adjust": "tukey"})
    )
    win._execute_and_show(spec)
    win._load_table(t_ca.table_id)
    win._create_graph_from_active()
    app.processEvents()
    assert win.graph_view.brackets_chk.isChecked() is True
    gp_saved = win.db.get_graph(win._active_graph_id)
    assert gp_saved.options["show_brackets"] is True
    win.close()

    # 5. Service API create_graph without options persists journal_90mm & passes QC
    with BioStatService(db_path, seed_if_empty=False) as svc:
        gp_api = svc.create_graph(t_dr.table_id, name="API Dose")
        assert gp_api["options"]["preset"] == "journal_90mm"
        assert gp_api["options"]["show_title"] is False
        assert gp_api["options"]["log_x"] is True
        aud_api = svc.audit_figure(graph_id=gp_api["graph_id"])
        assert aud_api["overall_status"] == "pass", aud_api["checks"]
