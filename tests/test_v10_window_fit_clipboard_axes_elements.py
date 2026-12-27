"""v10 UX upgrades: monitor-friendly window sizing, Copy for PowerPoint clipboard,
X & Y axis scaling/tick steps, and 4-tab per-element customization sidebar.

Uses exclusively isolated `tmp_path` SQLite databases; never touches ~/.biostat_studio.
"""

from __future__ import annotations

import io
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and Path(r"C:\Windows\Fonts").is_dir():
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import matplotlib
matplotlib.use("Agg")
import numpy as np
from matplotlib.figure import Figure
from PIL import Image
from PySide6.QtWidgets import QApplication

from biostat_studio.core.models import ColumnMeta, ColumnRole, TableType
from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.plot_engine import render_plot_to_axes


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_window_and_tabs_fit_standard_monitors(tmp_path: Path) -> None:
    app = _qapp()
    win = MainWindow(db_path=tmp_path / "fit.sqlite")
    try:
        # Even under wide offscreen font metrics, every tab <= 920 px and MainWindow <= 1120 px
        for i in range(win.workspace_tabs.count()):
            tw = win.workspace_tabs.widget(i).minimumSizeHint().width()
            assert tw <= 920, f"Tab {i} ({win.workspace_tabs.tabText(i)}) too wide: {tw}px"
        assert win.minimumSizeHint().width() <= 1120, f"MainWindow minHint too wide: {win.minimumSizeHint().width()}px"

        win.resize(1280, 760)
        win.show()
        app.processEvents()

        # Open Graph tab and confirm 4-tab inspector sidebar is fully visible inside window
        win._create_graph_from_active()
        app.processEvents()
        gv = win.graph_view
        assert gv.inspector_tabs.count() == 4
        assert gv.inspector_tabs.tabText(0).replace("&&", "&") == "Axes & Text"
        assert gv.inspector_tabs.tabText(1) == "Elements"
        assert gv.inspector_tabs.width() >= 280
        right_edge = gv.inspector_tabs.mapTo(win, gv.inspector_tabs.rect().topRight()).x()
        assert right_edge <= win.width() + 2, f"Sidebar clipped past right edge: {right_edge} > {win.width()}"
        assert gv.btn_copy_ppt.isVisible()
    finally:
        win.close()


def test_copy_to_clipboard_graph_and_layout_for_powerpoint(tmp_path: Path) -> None:
    app = _qapp()
    win = MainWindow(db_path=tmp_path / "clip.sqlite")
    try:
        win.resize(1280, 760)
        win.show()
        win._create_graph_from_active()
        app.processEvents()

        gv = win.graph_view
        ok_g = gv.copy_to_clipboard(dpi=300, silent=True)
        assert ok_g is True
        mime = app.clipboard().mimeData()
        assert mime.hasImage() is True
        assert mime.hasFormat("image/png") is True
        png_data = bytes(mime.data("image/png"))
        assert len(png_data) > 1000
        with Image.open(io.BytesIO(png_data)) as im:
            dpi_info = im.info.get("dpi")
            assert dpi_info is not None
            assert abs(float(dpi_info[0]) - 300.0) < 5.0

        # Blocked/stale graph refuses clipboard overwrite
        sentinel_text = "KEEP_CLIPBOARD"
        app.clipboard().setText(sentinel_text)
        gv._is_stale = True
        assert gv.copy_to_clipboard(dpi=300, silent=True) is False
        assert app.clipboard().text() == sentinel_text
        gv._is_stale = False

        # LayoutView clipboard copy works with real panel assigned
        win._refresh_layout_sources()
        lv = win.layout_view
        lv.set_sources(win.layout_view._sources)
        if lv._combos[0].count() > 1:
            lv._combos[0].setCurrentIndex(1)
        lv.render()
        ok_l = lv.copy_to_clipboard(dpi=300, silent=True)
        assert ok_l is True
        lmime = app.clipboard().mimeData()
        assert lmime.hasImage() is True
        assert lmime.hasFormat("image/png") is True
        with Image.open(io.BytesIO(bytes(lmime.data("image/png")))) as lim:
            assert lim.width > 500 and lim.height > 400
    finally:
        win.close()


def test_x_and_y_axis_scaling_and_tick_steps() -> None:
    cols = [
        ColumnMeta("Time_s", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Signal_mV", ColumnRole.VALUE),
        ColumnMeta("Series", ColumnRole.GROUP),
    ]
    rows = [
        [0.0, 10.0, "WT"], [5.0, 30.0, "WT"], [10.0, 20.0, "WT"], [15.0, 40.0, "WT"],
        [0.0, 8.0, "KO"], [5.0, 18.0, "KO"], [10.0, 14.0, "KO"], [15.0, 24.0, "KO"],
    ]

    for ptype in ("xy", "xy_line", "kinetic_trace", "restitution"):
        fig = Figure(figsize=(4.0, 3.0), dpi=100)
        ax = fig.add_subplot(111)
        rep = render_plot_to_axes(
            ax,
            f"Test {ptype}",
            cols,
            rows,
            ptype,
            style={
                "preset": "journal_90mm",
                "xmin": -2.0,
                "xmax": 20.0,
                "x_tick_step": 5.0,
                "ymin": 0.0,
                "ymax": 50.0,
                "y_tick_step": 10.0,
            },
        )
        assert rep.is_exportable, f"{ptype} blocked: {rep.blocking_issues}"
        xlo, xhi = ax.get_xlim()
        ylo, yhi = ax.get_ylim()
        assert np.isclose(xlo, -2.0) and np.isclose(xhi, 20.0), f"{ptype} xlim={(xlo, xhi)}"
        assert np.isclose(ylo, 0.0) and np.isclose(yhi, 50.0), f"{ptype} ylim={(ylo, yhi)}"
        xticks = [t for t in ax.get_xticks() if -2.01 <= t <= 20.01]
        assert len(xticks) >= 4 and np.allclose(np.diff(xticks), 5.0), f"{ptype} xticks={xticks}"

    # Safety guards: log_x with xmin <= 0 warns instead of crashing; tiny x_tick_step warns instead of freezing
    pos_rows = [[1.0, 10.0, "WT"], [10.0, 25.0, "WT"], [100.0, 40.0, "WT"]]
    fig2 = Figure(figsize=(4.0, 3.0), dpi=100)
    ax2 = fig2.add_subplot(111)
    rep_log = render_plot_to_axes(
        ax2, "Log X guard", cols, pos_rows, "xy",
        style={"preset": "journal_90mm", "log_x": True, "xmin": -5.0, "xmax": 200.0},
    )
    assert rep_log.is_exportable
    assert any("Log X min must be > 0" in w for w in rep_log.warnings)
    assert ax2.get_xlim()[0] > 0

    fig3 = Figure(figsize=(4.0, 3.0), dpi=100)
    ax3 = fig3.add_subplot(111)
    rep_step = render_plot_to_axes(
        ax3, "Tiny step guard", cols, rows, "xy",
        style={"preset": "journal_90mm", "xmin": 0.0, "xmax": 100.0, "x_tick_step": 0.1},
    )
    assert rep_step.is_exportable
    assert any("X tick step too small" in w for w in rep_step.warnings)


def test_per_element_customization_renders_and_persists(tmp_path: Path) -> None:
    app = _qapp()
    db_path = tmp_path / "elements.sqlite"
    win = MainWindow(db_path=db_path)
    try:
        cols = [ColumnMeta("Dose_nM", ColumnRole.TIME_OR_DOSE), ColumnMeta("Resp", ColumnRole.VALUE), ColumnMeta("Drug", ColumnRole.GROUP)]
        rows = [
            [1.0, 12.0, "A"], [2.0, 24.0, "A"], [3.0, 36.0, "A"],
            [1.0, 8.0, "B"], [2.0, 16.0, "B"], [3.0, 28.0, "B"],
        ]
        tbl = win.db.create_table(win.project_id, "ElemXY", TableType.XY, cols, rows)
        win._load_table(tbl.table_id)
        win._create_graph_from_active()
        gid = win._active_graph_id
        assert gid is not None

        gv = win.graph_view
        gv.xlabel_edit.setText("Concentration")
        gv.xunit_edit.setText("uM")
        gv.ylabel_edit.setText("Amplitude")
        gv.yunit_edit.setText("mV")
        gv.xmin_edit.setText("0")
        gv.xmax_edit.setText("5")
        gv.xstep_edit.setText("1")
        gv.ymin_edit.setText("0")
        gv.ymax_edit.setText("50")
        gv.ystep_edit.setText("10")
        gv.show_title_chk.setChecked(True)
        gv.title_pt_spin.setValue(12.0)
        gv.label_pt_spin.setValue(11.0)
        gv.tick_pt_spin.setValue(9.5)
        gv.legend_pt_spin.setValue(8.5)
        gv.spine_lw_spin.setValue(1.5)
        gv.data_lw_spin.setValue(2.2)
        gv.tick_dir_combo.setCurrentIndex(gv.tick_dir_combo.findData("in"))
        gv.box_spines_combo.setCurrentIndex(gv.box_spines_combo.findData(True))
        gv.alpha_spin.setValue(0.50)
        gv.legend_chk.setChecked(True)
        gv.legend_loc_combo.setCurrentIndex(gv.legend_loc_combo.findData("lower right"))
        gv._palette[1] = "#D55E00"
        gv._refresh_color_swatches()
        gv._on_user_change()
        app.processEvents()

        ax = gv.fig.axes[0]
        assert "Concentration" in ax.get_xlabel() and "uM" in ax.get_xlabel()
        assert "Amplitude" in ax.get_ylabel() and "mV" in ax.get_ylabel()
        assert np.isclose(ax.get_xlim()[0], 0.0) and np.isclose(ax.get_xlim()[1], 5.0)
        assert np.isclose(ax.get_ylim()[0], 0.0) and np.isclose(ax.get_ylim()[1], 50.0)
        assert np.isclose(ax.title.get_fontsize(), 12.0)
        assert np.isclose(ax.xaxis.label.get_fontsize(), 11.0)
        assert np.isclose(ax.spines["left"].get_linewidth(), 1.5)
        assert ax.spines["top"].get_visible() is True
        assert ax.spines["right"].get_visible() is True
        assert ax.get_legend() is not None
        assert np.isclose(ax.get_legend().get_texts()[0].get_fontsize(), 8.5)

        # Verify persistence across DB reload
        saved = win.db.get_graph(gid)
        opts = saved.options
        assert opts["xmin"] == 0.0 and opts["xmax"] == 5.0 and opts["x_tick_step"] == 1.0
        assert opts["title_pt"] == 12.0 and opts["label_pt"] == 11.0 and opts["tick_pt"] == 9.5
        assert opts["spine_lw"] == 1.5 and opts["data_lw"] == 2.2
        assert opts["tick_dir"] == "in" and opts["box_spines"] is True
        assert opts["alpha"] == 0.5 and opts["legend_loc"] == "lower right"
        assert opts["palette"][1].upper() == "#D55E00"

        # Reset overrides cleanly returns to Auto
        gv._reset_element_overrides()
        reset_opts = gv.get_style()
        assert reset_opts["title_pt"] is None and reset_opts["spine_lw"] is None
        assert reset_opts["tick_dir"] == "" and reset_opts["box_spines"] is None
    finally:
        win.close()
