"""Offscreen PySide6 GUI smoke tests + real screenshot capture for visual QC."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and Path(r"C:\Windows\Fonts").is_dir():
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtWidgets import QApplication

from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import AnalysisSpec
from biostat_studio.ui.main_window import MainWindow


def test_main_window_end_to_end_and_stale_flow(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "ui_test.sqlite")
    win.show()
    app.processEvents()

    # Seeded 5 demo tables present
    tables = win.db.list_tables(win.project_id)
    assert len(tables) == 5

    # Run real Python One-way ANOVA on Ca²⁺ transients demo table
    ca_tbl = tables[0]
    spec = AnalysisSpec(
        analysis_id="",
        project_id=win.project_id,
        table_id=ca_tbl["table_id"],
        name="One-way ANOVA — Ca²⁺",
        method_id="one_way_anova",
        engine_id="python_statsmodels",
        role_mapping={"value_col": "Value", "group_col": "Condition"},
        options={"ss_type": 3, "p_adjust": "tukey", "confidence_level": 0.95},
    )
    saved = win.db.save_analysis_spec(spec)
    win._execute_and_show(saved)
    app.processEvents()

    res = win.db.get_latest_run(saved.analysis_id)
    assert res is not None and res.status == "ok" and res.is_stale is False
    assert win.results_view.btn_export.isEnabled() is True

    # Capture real UI screenshots for lightweight visual QC if directory env var is set
    shot_dir = os.environ.get("BIOSTAT_SHOT_DIR")
    if shot_dir:
        out = Path(shot_dir)
        out.mkdir(parents=True, exist_ok=True)
        # 1) Spreadsheet view on GLP-1R / FRET nested demo (shows pseudoreplication banner + color-coded role columns!)
        fret_tbl = tables[1]
        win._load_table(fret_tbl["table_id"])
        win.workspace_tabs.setCurrentIndex(0)
        app.processEvents()
        win.grab().save(str(out / "01_spreadsheet_view.png"))

        # 2) Structured data view
        win.workspace_tabs.setCurrentIndex(1)
        app.processEvents()
        win.grab().save(str(out / "02_structured_view.png"))

        # 3) Results view (One-way ANOVA Ca²⁺)
        win._open_analysis(saved.analysis_id)
        app.processEvents()
        win.grab().save(str(out / "03_results_view.png"))

        # 4) SuperPlot graph view (GLP-1R / FRET) with customize panel
        win._load_table(fret_tbl["table_id"])
        win.workspace_tabs.setCurrentIndex(3)
        app.processEvents()
        win.grab().save(str(out / "04_superplot_graph.png"))

        # 5) Multi-panel Layout (A–D)
        win.workspace_tabs.setCurrentIndex(4)
        app.processEvents()
        win.grab().save(str(out / "05_layout_abcd.png"))

        # 6) Analyze dialog with per-method parameter stack
        from biostat_studio.ui.analyze_dialog import AnalyzeDialog
        scols_f, srows_f = spreadsheet_to_structured(win._active_table)
        adlg = AnalyzeDialog(win.project_id, win._active_table.table_id, win._active_table.name, scols_f, srows_f, win.runtime, parent=win)
        adlg.show()
        app.processEvents()
        adlg.grab().save(str(out / "06_analyze_dialog.png"))
        adlg.close()

        # Switch back to Ca table for edit -> stale test
        win._load_table(ca_tbl["table_id"])
        win._open_analysis(saved.analysis_id)

    # Edit cell in Ca table -> MUST mark analysis STALE and disable Export!
    win._load_table(ca_tbl["table_id"])
    win.sheet_model.setData(win.sheet_model.index(0, 0), "1.55")
    win._flush_active_table()
    app.processEvents()

    res_after = win.db.get_latest_run(saved.analysis_id)
    assert res_after is not None and res_after.is_stale is True
    assert win.results_view.btn_export.isEnabled() is False

    win.close()
