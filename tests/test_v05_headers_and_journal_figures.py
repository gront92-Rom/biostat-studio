"""v0.5 regression tests: auto-header paste + leading role inference, journal 90x62 mm
print-sized Okabe-Ito SuperPlot export (600 dpi PNG + TrueType PDF fonttype=42),
auto-generated figure caption, and explicit biological-unit mean summary.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib
matplotlib.use("Agg")
from matplotlib.figure import Figure
from PIL import Image
from PySide6.QtWidgets import QApplication

from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.io_tabular import infer_column_roles
from biostat_studio.core.models import (
    AnalysisSpec,
    ColumnMeta,
    ColumnRole,
    TableData,
    TableType,
)
from biostat_studio.ui.graph_view import MM, build_figure_caption, render_plot_to_axes
from biostat_studio.ui.main_window import MainWindow
from biostat_studio.validation.reference_cases import ct_motion_rm_demo as ct_atrial_motion_demo


def test_auto_header_paste_fov_cells_and_single_undo(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "hdr.sqlite")

    cols = [
        ColumnMeta("Dose_or_Time", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Response_1", ColumnRole.VALUE),
        ColumnMeta("Response_2", ColumnRole.VALUE),
    ]
    tbl = win.db.create_table(win.project_id, "FOV Paste", TableType.XY, cols, [[None, None, None]])
    win._load_table(tbl.table_id)

    tsv = (
        "FOV_02_Cell_01\tFOV_03_Cell_01\tFOV_04_Cell_01\tFOV_05_Cell_01\tFOV_06_Cell_01\n"
        "1.00923\t1.00918\t1.00688\t1.00695\t1.01079\n"
        "0.99854\t0.99718\t1.00236\t1.00319\t0.99753\n"
    )
    app.clipboard().setText(tsv)
    # Normal Ctrl+V paste (with_headers=False) MUST auto-promote Row 1 to headers!
    win.sheet_view.paste_from_clipboard(with_headers=False)
    app.processEvents()

    got_cols = win.sheet_model.get_columns()
    assert [c.name for c in got_cols] == [
        "FOV_02_Cell_01",
        "FOV_03_Cell_01",
        "FOV_04_Cell_01",
        "FOV_05_Cell_01",
        "FOV_06_Cell_01",
    ]
    assert all(c.role == ColumnRole.VALUE for c in got_cols)
    assert win.sheet_model.rowCount() == 2
    assert win.sheet_model.get_raw_value(0, 0) == 1.00923

    # Single Undo restores original template
    win.sheet_model.undo_stack.undo()
    assert [c.name for c in win.sheet_model.get_columns()] == ["Dose_or_Time", "Response_1", "Response_2"]
    win.close()


def test_infer_leading_column_roles_for_nested_and_xy() -> None:
    roles_ct = infer_column_roles(
        ["Patient", "Phase", "Region", "Strain"],
        [["P1", "Reservoir", "Roof", 24.5], ["P1", "Conduit", "Roof", 14.2]],
    )
    assert roles_ct == [ColumnRole.SUBJECT, ColumnRole.GROUP, ColumnRole.FACTOR, ColumnRole.VALUE]

    roles_xy = infer_column_roles(
        ["Time_s", "F_ratio"],
        [[0.0, 1.0], [1.0, 1.2]],
        table_type=TableType.XY,
    )
    assert roles_xy == [ColumnRole.TIME_OR_DOSE, ColumnRole.VALUE]


def test_blank_corner_a1_paste_names_row_label_and_keeps_values(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "blank_a1.sqlite")
    cols = [
        ColumnMeta("Control", ColumnRole.VALUE),
        ColumnMeta("Treatment", ColumnRole.VALUE),
    ]
    tbl = win.db.create_table(win.project_id, "BlankA1", TableType.COLUMN, cols, [[None, None]])
    win._load_table(tbl.table_id)

    tsv = "\tControl\tDrug\nRow_A\t1.0\t2.0\nRow_B\t1.1\t2.1\n"
    app.clipboard().setText(tsv)
    win.sheet_view.paste_from_clipboard(with_headers=False)
    app.processEvents()

    got = win.sheet_model.get_columns()
    assert [c.name for c in got] == ["Row_Label", "Control", "Drug"]
    assert [c.role for c in got] == [ColumnRole.LABEL, ColumnRole.VALUE, ColumnRole.VALUE]
    assert win.sheet_model.rowCount() == 2
    assert win.sheet_model.get_raw_value(0, 1) == 1.0
    win.close()


def test_existing_table_with_row1_headers_shows_promote_banner(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "existing.sqlite")

    cols = [
        ColumnMeta("Control", ColumnRole.VALUE),
        ColumnMeta("Treatment_A", ColumnRole.VALUE),
        ColumnMeta("Treatment_B", ColumnRole.VALUE),
    ]
    rows = [
        ["FOV_02_Cell_01", "FOV_03_Cell_01", "FOV_04_Cell_01"],
        [1.00923, 1.00918, 1.00688],
        [0.99854, 0.99718, 1.00236],
    ]
    tbl = win.db.create_table(win.project_id, "Old Paste", TableType.COLUMN, cols, rows)
    win._load_table(tbl.table_id)
    assert win.header_hint_bar.isHidden() is False

    win._promote_row1_headers()
    assert [c.name for c in win.sheet_model.get_columns()] == ["FOV_02_Cell_01", "FOV_03_Cell_01", "FOV_04_Cell_01"]
    assert win.sheet_model.rowCount() == 2
    assert win.header_hint_bar.isHidden() is True
    win.close()


def test_long_format_table_does_not_show_false_header_banner(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "long_ok.sqlite")
    name, ttype, cols, rows, _ = ct_atrial_motion_demo()
    tbl = win.db.create_table(win.project_id, name, ttype, cols, rows)
    win._load_table(tbl.table_id)
    assert win.header_hint_bar.isHidden() is True
    win.close()


def test_journal_90x62mm_superplot_export_and_caption(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "journal.sqlite")

    name, ttype, cols, rows, _ = ct_atrial_motion_demo()
    tbl = win.db.create_table(win.project_id, name, ttype, cols, rows)
    win._load_table(tbl.table_id)
    win._create_graph_from_active()
    app.processEvents()

    assert win.graph_view.current_plot_type() == "superplot"
    assert win.graph_view.current_preset_key() == "journal_90mm"
    assert win.graph_view.err_combo.currentData() == "sem"
    assert win.graph_view.connect_units_chk.isChecked() is True
    assert win.graph_view.show_title_chk.isChecked() is False
    assert win.graph_view.btn_png.isEnabled() is True
    assert matplotlib.rcParams["font.sans-serif"][0] == "Arial"

    # Caption populated with N=3 Patients and n=18 observations
    cap = win.graph_view.caption_box.toPlainText()
    assert "N = 3" in cap and "n = 18" in cap and "SEM" in cap and "90 × 62 mm" in cap

    # Export exact 90 x 62 mm PNG at 600 dpi (2126 x 1465 px) + PDF (fonttype=42)
    png_p = tmp_path / "ct_superplot_90mm.png"
    pdf_p = tmp_path / "ct_superplot_90mm.pdf"
    assert win.graph_view.export_to_path(png_p, "png") is True
    assert win.graph_view.export_to_path(pdf_p, "pdf") is True
    assert png_p.exists() and pdf_p.exists()
    assert matplotlib.rcParams["pdf.fonttype"] == 42

    with Image.open(png_p) as im:
        exp_w = round(90.0 / 25.4 * 600)
        exp_h = round(62.0 / 25.4 * 600)
        assert abs(im.width - exp_w) <= 2, f"Expected width {exp_w}, got {im.width}"
        assert abs(im.height - exp_h) <= 2, f"Expected height {exp_h}, got {im.height}"
        dpi_x, dpi_y = im.info.get("dpi", (0, 0))
        assert abs(dpi_x - 600) < 2 and abs(dpi_y - 600) < 2

    raw_pdf = pdf_p.read_bytes()
    assert raw_pdf.startswith(b"%PDF-")
    mb = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", raw_pdf)
    assert mb is not None
    w_mm = float(mb.group(1)) * 25.4 / 72.0
    assert abs(w_mm - 90.0) < 1.0

    # Verify SuperPlot draws connected patient diamonds, clean axes, round step-5 Y ticks & legend
    scols, srows = spreadsheet_to_structured(tbl)
    fig = Figure(figsize=(90.0 * MM, 62.0 * MM), layout="constrained")
    ax = fig.add_subplot(111)
    render_plot_to_axes(
        ax,
        name,
        scols,
        srows,
        "superplot",
        {
            "preset": "journal_90mm",
            "error_bars": "sem",
            "connect_units": True,
            "show_legend": True,
            "show_title": False,
        },
    )
    assert ax.get_title() == ""
    assert ax.get_xlabel() == ""
    x_lo, x_hi = ax.get_xlim()
    assert (x_hi - x_lo) < 2.8, f"Expected tight journal xlim span < 2.8, got {x_hi - x_lo:.3f}"
    # Harmonized marker edge widths match 7 pt Arial stem (>= 0.65 pt)
    assert len(ax.collections) >= 2
    for coll in ax.collections:
        lws = coll.get_linewidths()
        assert len(lws) > 0 and min(lws) >= 0.65, f"Marker stroke too thin: {lws}"
    assert list(ax.get_yticks()) == [5.0, 10.0, 15.0, 20.0, 25.0, 30.0]
    leg = ax.get_legend()
    assert leg is not None
    leg_labels = [t.get_text() for t in leg.get_texts()]
    assert "Patient 1" in leg_labels
    assert "Single observation" in leg_labels
    assert "Mean ± SEM" in leg_labels
    # Patient trend lines drawn across phases
    assert len(ax.lines) >= 3
    win.close()


def test_journal_compact_72x50_and_arial_mathtext_no_missing_glyphs(tmp_path: Path) -> None:
    import warnings
    from biostat_studio.ui.plot_engine import export_plot_figure

    name, ttype, cols, rows, _ = ct_atrial_motion_demo()
    scols, srows = spreadsheet_to_structured(TableData("ct", "p", name, ttype, cols, rows))
    out_png = tmp_path / "compact_72x50.png"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        rep = export_plot_figure(
            out_png,
            "png",
            "Ca²⁺ transient",
            scols,
            srows,
            "superplot",
            style={
                "preset": "journal_compact",
                "error_bars": "sem",
                "connect_units": True,
                "show_title": True,
                "ylabel": "ΔR/R₀",
            },
        )
    assert rep.is_exportable and out_png.exists()
    missing_glyph_warns = [str(w.message) for w in caught if "missing from font(s) Arial" in str(w.message)]
    assert not missing_glyph_warns, f"Unexpected missing Arial glyph warnings: {missing_glyph_warns}"
    with Image.open(out_png) as im:
        exp_w = round(72.0 / 25.4 * 600)
        exp_h = round(50.0 / 25.4 * 600)
        assert abs(im.width - exp_w) <= 2, f"Expected width {exp_w}, got {im.width}"
        assert abs(im.height - exp_h) <= 2, f"Expected height {exp_h}, got {im.height}"
        dpi_x, dpi_y = im.info.get("dpi", (0, 0))
        assert abs(dpi_x - 600) < 2 and abs(dpi_y - 600) < 2


def test_explicit_biological_unit_mean_summary_and_brackets(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "biosum.sqlite")

    name, ttype, cols, rows, _ = ct_atrial_motion_demo()
    tbl = win.db.create_table(win.project_id, name, ttype, cols, rows)
    win._load_table(tbl.table_id)

    spec = win.db.save_analysis_spec(
        AnalysisSpec(
            "",
            win.project_id,
            tbl.table_id,
            "Unit-Mean ANOVA",
            "one_way_anova",
            "python_statsmodels",
            {"value_col": "Strain", "group_col": "Phase", "subject_col": "Patient"},
            {
                "ss_type": 3,
                "p_adjust": "tukey",
                "confidence_level": 0.95,
                "summarize_by_subject_mean": True,
                "summary_subject_col": "Patient",
            },
        )
    )
    win._execute_and_show(spec)
    res = win.db.get_latest_run(spec.analysis_id)
    assert res is not None and res.status == "ok"
    assert any(w["code"] == "BIOLOGICAL_UNIT_MEAN_SUMMARY" for w in res.warnings)
    # 18 obs collapsed to 9 (3 patients x 3 phases) -> n=3 per phase!
    grp_summary = {r["group"]: r for r in res.summary_tables[0]["rows"]}
    assert grp_summary["Reservoir"]["n"] == 3
    assert "Explicit biological-unit mean summary" in res.methods_text_en
    win.close()
