"""v0.4 UI/UX regression tests: light theme contrast, XY blank template filtering,
plot-type switching & persistence, smart AnalyzeDialog defaults, Results->Graph,
and non-destructive table archiving preserving immutable snapshots.
"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib
matplotlib.use("Agg")
from matplotlib.figure import Figure
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from biostat_studio.core.config import detect_runtime
from biostat_studio.core.database import BioStatDatabase
from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import (
    AnalysisSpec,
    ColumnMeta,
    ColumnRole,
    TableData,
    TableType,
)
from biostat_studio.ui.analyze_dialog import AnalyzeDialog
from biostat_studio.ui.graph_view import (
    PLOT_TYPE_ITEMS,
    infer_default_plot_type,
    render_plot_to_axes,
)
from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.table_model import BioStatTableModel
from biostat_studio.ui.theme import apply_light_theme


def _rel_luminance(c: QColor) -> float:
    def ch(v: int) -> float:
        x = v / 255.0
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())


def _contrast_ratio(fg: QColor, bg: QColor) -> float:
    l1, l2 = sorted([_rel_luminance(fg), _rel_luminance(bg)], reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def test_light_theme_forces_fusion_and_high_contrast_palette() -> None:
    app = QApplication.instance() or QApplication([])
    # Simulate OS Dark Mode palette BEFORE calling apply_light_theme
    dark_pal = QPalette()
    dark_pal.setColor(QPalette.Base, QColor("#121212"))
    dark_pal.setColor(QPalette.Text, QColor("#ffffff"))
    dark_pal.setColor(QPalette.WindowText, QColor("#ffffff"))
    app.setPalette(dark_pal)

    apply_light_theme(app)
    assert str(app.property("biostat_base_style") or "").lower() == "fusion"
    pal = app.palette()
    assert _contrast_ratio(pal.color(QPalette.Text), pal.color(QPalette.Base)) >= 10.0
    assert _contrast_ratio(pal.color(QPalette.WindowText), pal.color(QPalette.Window)) >= 10.0
    assert _contrast_ratio(pal.color(QPalette.HighlightedText), pal.color(QPalette.Highlight)) >= 7.0

    # BioStatTableModel must ALWAYS return explicit dark ForegroundRole
    model = BioStatTableModel([ColumnMeta("X"), ColumnMeta("Y")], [[0, 161.375], [0.001, 159.2969]])
    fg = model.data(model.index(1, 1), Qt.ForegroundRole)
    assert fg is not None
    assert _contrast_ratio(fg.color(), QColor("#ffffff")) >= 10.0

    # Excluded cell gets distinct dark-red foreground
    model.set_excluded_cells([[0, 1]])
    fg_ex = model.data(model.index(0, 1), Qt.ForegroundRole)
    assert fg_ex.color().name().lower() == "#991b1b"


def test_xy_template_drops_empty_response2_and_selects_xy_plot(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "xy.sqlite")

    cols = [
        ColumnMeta("Dose_or_Time", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Response_1", ColumnRole.VALUE),
        ColumnMeta("Response_2", ColumnRole.VALUE),
    ]
    rows = [[0.0, 161.375, None], [0.001, 159.2969, None], [0.002, 155.8281, None], [0.003, 155.25, None]]
    tbl = win.db.create_table(win.project_id, "Pasted XY", TableType.XY, cols, rows)

    scols, srows = spreadsheet_to_structured(tbl, drop_missing_values=False)
    # Unused 100%-blank Response_2 MUST be omitted so Structured view has 4 rows, not 8!
    assert len(srows) == 4
    assert all(r[2] == "Response_1" for r in srows)

    # All-blank template keeps all columns
    blank_tbl = TableData("tb", "p", "Blank XY", TableType.XY, cols, [[None, None, None], [None, None, None]])
    _, blank_srows = spreadsheet_to_structured(blank_tbl, drop_missing_values=False)
    assert len(blank_srows) == 4

    assert infer_default_plot_type(TableType.XY, scols, srows) == "xy"

    win._load_table(tbl.table_id)
    assert win.graph_view.current_plot_type() == "xy"
    win._create_graph_from_active()
    gps = win.db.list_graphs(win.project_id)
    assert len(gps) == 1 and gps[0].graph_type == "xy"
    win.close()


def test_all_7_plot_types_render_and_persist_across_reload(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "graphs.sqlite")

    # Confirm all 7 plot types registered in GraphView combo
    combo_keys = [win.graph_view.plot_type.itemData(i) for i in range(win.graph_view.plot_type.count())]
    assert combo_keys == [k for _, k in PLOT_TYPE_ITEMS]
    assert len(combo_keys) == 7

    # Check direct rendering on XY table (including explicit notices for missing roles)
    cols = [
        ColumnMeta("Dose_or_Time", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Response_1", ColumnRole.VALUE),
    ]
    rows = [[0.0, 160.0], [1.0, 150.0], [2.0, 145.0], [3.0, 140.0]]
    xy_tbl = win.db.create_table(win.project_id, "XY Test", TableType.XY, cols, rows)
    scols, srows = spreadsheet_to_structured(xy_tbl)

    # xy_line MUST draw a connecting line
    fig = Figure()
    ax = fig.add_subplot(111)
    render_plot_to_axes(ax, "XY Line", scols, srows, "xy_line")
    assert len(ax.lines) == 1

    # bar_points MUST draw bar patches
    fig2 = Figure()
    ax2 = fig2.add_subplot(111)
    render_plot_to_axes(ax2, "Bar", scols, srows, "bar_points")
    assert len(ax2.patches) >= 1

    # superplot without SUBJECT MUST draw explicit warning notice (no silent fallback)
    fig3 = Figure()
    ax3 = fig3.add_subplot(111)
    render_plot_to_axes(ax3, "SuperPlot No Unit", scols, srows, "superplot")
    assert any("requires a Biological Unit column" in t.get_text() for t in ax3.texts)

    # paired with only 1 group MUST draw explicit warning notice
    fig4 = Figure()
    ax4 = fig4.add_subplot(111)
    render_plot_to_axes(ax4, "Paired 1 Group", scols, srows, "paired")
    assert any("Paired plot requires" in t.get_text() for t in ax4.texts)

    # Persistence: create graph -> user changes combo to xy_line -> edit table -> reopen graph
    win._load_table(xy_tbl.table_id)
    win._create_graph_from_active()
    gp_id = win._active_graph_id
    assert gp_id is not None

    idx_line = win.graph_view.plot_type.findData("xy_line")
    win.graph_view.plot_type.setCurrentIndex(idx_line)
    app.processEvents()
    assert win.db.get_graph(gp_id).graph_type == "xy_line"

    # Mutate table -> must stay xy_line, NEVER reset to grouped_scatter!
    win.sheet_model.setData(win.sheet_model.index(0, 1), "162.5")
    win._flush_active_table()
    assert win.graph_view.current_plot_type() == "xy_line"

    # Reopen from DB -> still xy_line
    win._open_graph(gp_id)
    assert win.graph_view.current_plot_type() == "xy_line"
    win.close()


def test_analyze_dialog_smart_defaults_and_results_to_graph(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    rt = detect_runtime()

    xy_cols = [ColumnMeta("Row_ID", ColumnRole.LABEL), ColumnMeta("Dose_or_Time", ColumnRole.TIME_OR_DOSE), ColumnMeta("Condition", ColumnRole.GROUP), ColumnMeta("Value", ColumnRole.VALUE)]
    xy_rows = [[1, 0.0, "R1", 10.0], [2, 1.0, "R1", 8.0], [3, 2.0, "R1", 6.0]]
    dlg_xy = AnalyzeDialog("p", "t", "XY", xy_cols, xy_rows, rt, table_type=TableType.XY)
    assert dlg_xy._current_method is not None and dlg_xy._current_method.method_id == "nonlinear_regression"
    dlg_xy.close()

    rm_cols = [ColumnMeta("Animal", ColumnRole.SUBJECT), ColumnMeta("Condition", ColumnRole.GROUP), ColumnMeta("Value", ColumnRole.VALUE)]
    rm_rows = [["M1", "Pre", 1.0], ["M1", "Post", 2.0]]
    dlg_rm = AnalyzeDialog("p", "t", "RM", rm_cols, rm_rows, rt, table_type=TableType.REPEATED_MEASURES)
    assert dlg_rm._current_method is not None and dlg_rm._current_method.method_id == "rm_anova"
    dlg_rm.close()

    # Results -> Plot in Graph button end-to-end
    win = MainWindow(db_path=tmp_path / "r2g.sqlite")
    ca_tbl = win.db.list_tables(win.project_id)[0]
    spec = win.db.save_analysis_spec(
        AnalysisSpec("", win.project_id, ca_tbl["table_id"], "ANOVA", "one_way_anova", "python_statsmodels", {"value_col": "Value", "group_col": "Condition"}, {"ss_type": 3, "p_adjust": "tukey"})
    )
    win._execute_and_show(spec)
    assert win.results_view.btn_plot.isEnabled() is True
    win.results_view.btn_plot.click()
    app.processEvents()
    assert win.workspace_tabs.currentIndex() == 3
    assert win.graph_view.brackets_chk.isChecked() is True
    win.close()


def test_archive_table_preserves_immutable_snapshots(tmp_path: Path) -> None:
    db_file = tmp_path / "arch.sqlite"
    with BioStatDatabase(db_file) as db:
        pid = db.create_project("Arch")
        tbl = db.create_table(pid, "Scratch", TableType.COLUMN, [ColumnMeta("A")], [[1.0], [2.0]])
        snaps_before = db.list_snapshots(tbl.table_id)
        assert len(snaps_before) == 1
        assert len(db.list_tables(pid)) == 1

        db.archive_table(tbl.table_id)
        assert len(db.list_tables(pid)) == 0
        assert len(db.list_tables(pid, include_archived=True)) == 1
        # Immutable snapshot MUST still be intact!
        assert len(db.list_snapshots(tbl.table_id)) == 1
