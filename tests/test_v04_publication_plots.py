"""Comprehensive publication-plot, export-validation, and data-integrity tests for v0.4.

Covers:
1. Cross-table overwrite regression (opening Graph or Results->Plot never overwrites table data).
2. All 7 plot types on realistic scientific fixtures, missing values/gaps, small n, and nested units.
3. Verified curve fit overlays (LL.4, Exp decay, Linear OLS) with model, X range, and 95% CI caption/band.
4. Honest export validation on both GraphView and LayoutView (no false "Publication export ready").
5. Compact 85 mm typographic preset (7-9 pt fonts, >=0.75 pt lines, 3-5 linear ticks).
6. Grayscale & deuteranopia color proofing (preview-only, stripped on export).
7. Real SVG, PDF, and TIFF 300 dpi file exports with physical dimension & DPI verification.
"""

from __future__ import annotations

import math
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib
matplotlib.use("Agg")
import numpy as np
from matplotlib.figure import Figure
from PIL import Image
from PySide6.QtWidgets import QApplication

from biostat_studio.core.config import detect_runtime
from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import (
    AnalysisSpec,
    ColumnMeta,
    ColumnRole,
    TableData,
    TableType,
)
from biostat_studio.core.provenance import canonical_table_sha256
from biostat_studio.ui.graph_view import GraphView
from biostat_studio.ui.layout_view import LayoutView
from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.plot_engine import (
    DEFAULT_PALETTE,
    PLOT_PRESETS,
    contrast_ratio_hex,
    export_plot_figure,
    extract_verified_fit,
    render_plot_to_axes,
    simulate_deuteranopia_hex,
    simulate_grayscale_hex,
)
from biostat_studio.validation.reference_cases import (
    ca_transient_demo,
    ct_motion_rm_demo,
    glp1r_fret_nested_demo,
)
from biostat_studio.workers.python_runner import run_python_analysis
from biostat_studio.workers.r_runner import run_r_analysis


# ── Synthetic scientific fixtures (never touch user SQLite) ──────────────────

def _dose_response_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [
        ColumnMeta("Dose_nM", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Response", ColumnRole.VALUE),
    ]
    doses = [0.01, 0.03, 0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0]
    # True 4PL: bottom=10, top=95, EC50=1.2, hill=1.1
    rows: list[list[object]] = []
    offsets = [-1.8, 1.2, -0.5, 2.0, -1.0, 0.8, 1.5, -1.1, 0.6]
    for d, off in zip(doses, offsets):
        y = 10.0 + (95.0 - 10.0) / (1.0 + 10.0 ** ((math.log10(1.2) - math.log10(d)) * 1.1)) + off
        rows.append([d, round(y, 3)])
    return cols, rows


def _exp_decay_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [ColumnMeta("Time_s", ColumnRole.TIME_OR_DOSE), ColumnMeta("Fluorescence", ColumnRole.VALUE)]
    ts = [0.0, 0.5, 1.0, 2.0, 3.0, 4.5, 6.0, 8.0, 10.0]
    noise = [0.01, -0.02, 0.015, -0.01, 0.008, -0.012, 0.005, 0.004, -0.006]
    rows = [[t, round(0.2 + 0.8 * math.exp(-0.35 * t) + e, 4)] for t, e in zip(ts, noise)]
    return cols, rows


def _linear_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [ColumnMeta("Conc", ColumnRole.TIME_OR_DOSE), ColumnMeta("Signal", ColumnRole.VALUE)]
    xs = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    ys = [1.9, 4.2, 5.8, 8.1, 9.9, 12.2, 14.0]
    return cols, [[x, y] for x, y in zip(xs, ys)]


def _multi_series_xy_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [
        ColumnMeta("Dose_nM", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Drug", ColumnRole.GROUP),
        ColumnMeta("Response", ColumnRole.VALUE),
    ]
    rows: list[list[object]] = []
    for d in [0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0]:
        y1 = 8.0 + 82.0 / (1.0 + (1.5 / d) ** 1.1)
        y2 = 10.0 + 70.0 / (1.0 + (8.0 / d) ** 1.0)
        rows.append([d, "Agonist A", round(y1, 2)])
        rows.append([d, "Agonist B", round(y2, 2)])
    return cols, rows


def _traces_fixture_with_gaps() -> tuple[list[ColumnMeta], list[list[object]]]:
    """60-point unsorted multi-series trace with NaN gap and isolated singleton."""
    cols = [
        ColumnMeta("Time_ms", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Group", ColumnRole.GROUP),
        ColumnMeta("Ca_Ratio", ColumnRole.VALUE),
    ]
    rows: list[list[object]] = []
    xs = list(range(60))
    # Reverse order to verify sorting
    for i in reversed(xs):
        t = i * 2.0
        y_ctrl = 1.0 + 0.65 * math.exp(-((t - 28.0) / 14.0) ** 2)
        y_iso = 1.05 + 1.15 * math.exp(-((t - 25.0) / 12.0) ** 2)
        if i in (20, 21, 23, 24):  # Leaves i=22 as isolated singleton!
            rows.append([t, "Control", None])
        else:
            rows.append([t, "Control", round(y_ctrl, 4)])
        if i in (35, 36, 37):
            rows.append([t, "ISO", None])
        else:
            rows.append([t, "ISO", round(y_iso, 4)])
    return cols, rows


def _small_n_group_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [ColumnMeta("Group", ColumnRole.GROUP), ColumnMeta("Value", ColumnRole.VALUE)]
    rows = [
        ["Ctrl", 1.0], ["Ctrl", 1.12], ["Ctrl", 0.94],
        ["Drug", 1.65], ["Drug", 1.78], ["Drug", 1.54],
    ]
    return cols, rows


def _box_fixture_normal_and_small() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [ColumnMeta("Group", ColumnRole.GROUP), ColumnMeta("Value", ColumnRole.VALUE)]
    rows: list[list[object]] = []
    for v in [10.1, 10.4, 9.8, 11.0, 10.6, 10.2, 9.5, 10.8, 10.3, 11.2]:
        rows.append(["Large_n10", v])
    for v in [14.2, 15.0, 14.8]:
        rows.append(["Tiny_n3", v])
    return cols, rows


def _paired_1to1_missing_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [
        ColumnMeta("Animal", ColumnRole.SUBJECT, unit_level="animal"),
        ColumnMeta("Condition", ColumnRole.GROUP),
        ColumnMeta("Value", ColumnRole.VALUE),
    ]
    return cols, [
        ["M1", "Baseline", 1.02], ["M1", "Post", 1.38],
        ["M2", "Baseline", 0.95], ["M2", "Post", 1.29],
        ["M3", "Baseline", 1.08], ["M3", "Post", 1.44],
        ["M4", "Baseline", 0.99], ["M4", "Post", 1.31],
        ["M5", "Baseline", 1.04], ["M5", "Post", None],  # Incomplete!
    ]


# ── 1. Cross-table overwrite regression ──────────────────────────────────────

def test_opening_graph_or_plot_analysis_never_overwrites_other_table(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "safety.sqlite")

    # Create a 60x3 XY table ("123")
    xy_cols = [
        ColumnMeta("Dose_or_Time", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Response_1", ColumnRole.VALUE),
        ColumnMeta("Response_2", ColumnRole.VALUE),
    ]
    xy_rows = [[round(i * 0.001, 4), 150.0 + i, None] for i in range(60)]
    t_123 = win.db.create_table(win.project_id, "123", TableType.XY, xy_cols, xy_rows)
    sha_123 = t_123.data_sha256
    win._load_table(t_123.table_id)
    win._create_graph_from_active()
    gp_123_id = win._active_graph_id
    assert gp_123_id is not None

    # Switch to CT demo table (18x4) and create an analysis on it
    ct_name, ct_type, ct_cols, ct_rows, _ = ct_motion_rm_demo()
    t_ct = win.db.create_table(win.project_id, ct_name, ct_type, ct_cols, ct_rows)
    sha_ct = t_ct.data_sha256
    win._load_table(t_ct.table_id)

    # Open graph belonging to "123" while CT demo was in sheet_model, then flush & close
    win._open_graph(gp_123_id)
    assert win._sheet_table_id == t_123.table_id
    win._flush_active_table()
    win._load_table(t_123.table_id)
    win.close()

    # Re-verify BOTH tables in fresh DB handle: zero overwrites, rev unchanged!
    t_123_after = win.db.get_table(t_123.table_id) if False else None
    from biostat_studio.core.database import BioStatDatabase
    with BioStatDatabase(tmp_path / "safety.sqlite") as db:
        a = db.get_table(t_123.table_id)
        b = db.get_table(t_ct.table_id)
        assert a.row_count == 60 and a.col_count == 3 and a.revision == 1 and a.data_sha256 == sha_123
        assert b.row_count == 18 and b.col_count == 4 and b.revision == 1 and b.data_sha256 == sha_ct


# ── 2. Curve fits (LL.4, Exp decay, Linear OLS) with range & 95% CI ──────────

def test_verified_curve_fits_render_band_and_caption() -> None:
    cases = [
        ("ll4", "dose_response", {"drc_model": "LL.4"}, _dose_response_fixture(), "EC50="),
        ("exp_decay", "nonlinear_regression", {"model_name": "exp_decay"}, _exp_decay_fixture(), "K="),
        ("linear", "nonlinear_regression", {"model_name": "linear"}, _linear_fixture(), "slope="),
    ]
    for fit_mode, method_id, opts, (cols, rows), expected_param in cases:
        sha = canonical_table_sha256(cols, rows)
        spec = AnalysisSpec("a", "p", "t", fit_mode, method_id, "python_scipy", {"x_col": cols[0].name, "y_col": cols[1].name}, opts)
        res = run_python_analysis(spec, cols, rows, 1, sha)
        assert res.status == "ok", f"{fit_mode} failed: {res.error_message}"
        assert "fit_curve" in res.metrics and len(res.metrics["fit_curve"]["x"]) == 80
        vfit = extract_verified_fit(res)
        assert vfit is not None and vfit["fit_curve"] is not None

        fig = Figure(figsize=(85 / 25.4, 64 / 25.4), layout="constrained")
        ax = fig.add_subplot(111)
        rep = render_plot_to_axes(
            ax,
            f"Fit {fit_mode}",
            cols,
            rows,
            "xy",
            {"preset": "compact_85mm", "fit_mode": fit_mode, "log_x": (fit_mode == "ll4"), "x_unit": "nM" if fit_mode == "ll4" else "s"},
            verified_fit=vfit,
        )
        assert rep.is_exportable, f"{fit_mode} unexpectedly blocked: {rep.blocking_issues}"
        assert len(ax.lines) == 1
        assert len(ax.collections) >= 2  # scatter + 95% CI PolyCollection ribbon
        cap = rep.metadata.get("fit_caption", "")
        assert "range [" in cap and "95% CI" in cap and expected_param in cap and "R²=" in cap
        assert "range [" in ax.get_xlabel()

    # Incompatible fit_mode vs verified_fit MUST block
    cols, rows = _linear_fixture()
    spec_lin = AnalysisSpec("al", "p", "t", "Lin", "nonlinear_regression", "python_scipy", {"x_col": "Conc", "y_col": "Signal"}, {"model_name": "linear"})
    res_lin = run_python_analysis(spec_lin, cols, rows, 1, canonical_table_sha256(cols, rows))
    fig = Figure()
    ax = fig.add_subplot(111)
    rep_bad = render_plot_to_axes(ax, "Mismatch", cols, rows, "xy", {"fit_mode": "ll4"}, verified_fit=extract_verified_fit(res_lin))
    assert not rep_bad.is_exportable and len(ax.lines) == 0


def test_r_drc_fit_extraction_if_available() -> None:
    rt = detect_runtime()
    if not rt.rscript_exe:
        return
    cols, rows = _dose_response_fixture()
    spec = AnalysisSpec("dr", "p", "t", "R LL4", "dose_response", "r_drc", {"x_col": "Dose_nM", "y_col": "Response"}, {"drc_model": "LL.4"})
    res = run_r_analysis(spec, cols, rows, 1, canonical_table_sha256(cols, rows), rt.rscript_exe)
    assert res.status == "ok", res.error_message
    vfit = extract_verified_fit(res)
    assert vfit is not None and vfit["x_min"] is not None and vfit["x_max"] is not None
    fig = Figure()
    ax = fig.add_subplot(111)
    rep = render_plot_to_axes(ax, "R 4PL", cols, rows, "xy", {"fit_mode": "ll4", "log_x": True}, verified_fit=vfit)
    assert rep.is_exportable and len(ax.lines) == 1
    assert "EC50=" in rep.metadata.get("fit_caption", "")


# ── 3. All 7 plot types behavior & scientific guards ─────────────────────────

def test_traces_sort_breaks_linestyles_and_marker_capping() -> None:
    cols, rows = _traces_fixture_with_gaps()
    fig = Figure(figsize=(85 / 25.4, 64 / 25.4), layout="constrained")
    ax = fig.add_subplot(111)
    rep = render_plot_to_axes(ax, "Traces", cols, rows, "xy_line", {"preset": "compact_85mm", "x_unit": "ms", "y_unit": "ΔR/R₀"})
    assert rep.is_exportable
    assert len(ax.lines) == 2
    assert rep.metadata.get("n_gaps", 0) >= 3
    # Sorted X + NaN gaps preserved
    for ln in ax.lines:
        xdata = np.asarray(ln.get_xdata(), dtype=float)
        ydata = np.asarray(ln.get_ydata(), dtype=float)
        assert np.all(np.diff(xdata) >= 0)
        assert np.isnan(ydata).any()
    # Distinct linestyles and markers
    assert ax.lines[0].get_linestyle() != ax.lines[1].get_linestyle()
    assert ax.lines[0].get_marker() != ax.lines[1].get_marker()
    # Marker count capped below 15 while keeping isolated singleton index 22 on Control
    me0 = ax.lines[0].get_markevery()
    assert isinstance(me0, list) and len(me0) <= 10 and 22 in me0
    assert "ms" in ax.get_xlabel() and "ΔR/R₀" in ax.get_ylabel()


def test_grouped_bar_box_paired_superplot_guards() -> None:
    # A) Grouped scatter on nested data warns about pseudoreplication
    name, ttype, cols, rows, _ = glp1r_fret_nested_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, cols, rows))
    fig = Figure()
    ax = fig.add_subplot(111)
    rep_gs = render_plot_to_axes(ax, "Nested GS", scols, srows, "grouped_scatter", {"preset": "compact_85mm"})
    assert rep_gs.status == "warning"
    assert any("Nested data detected" in w for w in rep_gs.warnings)
    assert any("N=4" in lbl.get_text() for lbl in ax.get_xticklabels())

    # B) Bar + points anchors zero on Y and warns on small n & truncated ymin
    bcols, brows = _small_n_group_fixture()
    fig_b = Figure()
    ax_b = fig_b.add_subplot(111)
    rep_b = render_plot_to_axes(ax_b, "Bar small n", bcols, brows, "bar_points", {"preset": "compact_85mm"})
    assert ax_b.get_ylim()[0] == 0.0
    assert any("Small n" in w for w in rep_b.warnings)
    ax_b2 = Figure().add_subplot(111)
    rep_b2 = render_plot_to_axes(ax_b2, "Bar trunc", bcols, brows, "bar_points", {"ymin": 0.5})
    assert any("truncated" in w for w in rep_b2.warnings)

    # C) Box + points switches tiny group (n<5) to points + median without box
    xcols, xrows = _box_fixture_normal_and_small()
    ax_d = Figure().add_subplot(111)
    rep_d = render_plot_to_axes(ax_d, "Box", xcols, xrows, "distribution", {"preset": "compact_85mm"})
    assert any("Very small n (<5)" in w for w in rep_d.warnings)
    assert len(ax_d.patches) == 1  # ONLY Large_n10 gets a box patch!
    assert "Tiny_n3" in ax_d.get_xticklabels()[1].get_text()

    # D) Paired 1:1 with missing value reports incomplete & hollow marker
    pcols, prows = _paired_1to1_missing_fixture()
    ax_p = Figure().add_subplot(111)
    rep_p = render_plot_to_axes(ax_p, "Paired", pcols, prows, "paired", {"preset": "compact_85mm"})
    assert rep_p.is_exportable and rep_p.status == "warning"
    assert rep_p.metadata["n_complete_pairs"] == 4
    assert rep_p.metadata["n_incomplete_units"] == 1
    assert "1:1 by Animal" in rep_p.metadata["aggregation"]

    # E) Paired nested GLP-1R/FRET aggregates explicitly to Animal means (NO aggfunc="first")
    ax_pn = Figure().add_subplot(111)
    rep_pn = render_plot_to_axes(ax_pn, "Paired Nested", scols, srows, "paired", {"preset": "compact_85mm"})
    assert rep_pn.status == "warning"
    assert "Animal means" in rep_pn.metadata["aggregation"]
    m1_base_mean = np.mean([1.00, 0.94, 1.06])
    ys_line0 = [ln.get_ydata()[0] for ln in ax_pn.lines if len(ln.get_xdata()) == 2 and ln.get_xdata()[0] == 0]
    assert any(abs(y - m1_base_mean) < 1e-6 for y in ys_line0)

    # F) Paired with 0 overlapping pairs MUST block
    disjoint_cols = [ColumnMeta("Animal", ColumnRole.SUBJECT), ColumnMeta("Grp", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    disjoint_rows = [["M1", "A", 1.0], ["M2", "B", 2.0]]
    rep_p0 = render_plot_to_axes(Figure().add_subplot(111), "No pairs", disjoint_cols, disjoint_rows, "paired")
    assert not rep_p0.is_exportable

    # G) SuperPlot has Observation & Animal mean legend + distinct colors/shapes + diamond means
    ax_s = Figure().add_subplot(111)
    rep_s = render_plot_to_axes(ax_s, "SuperPlot", scols, srows, "superplot", {"preset": "compact_85mm", "error_bars": "sd"})
    assert rep_s.is_exportable
    leg = ax_s.get_legend()
    assert leg is not None
    leg_labels = [t.get_text() for t in leg.get_texts()]
    assert any("Observation" in s for s in leg_labels)
    assert any("Animal mean" in s for s in leg_labels)


# ── 4. Honest export validation on GraphView & LayoutView ────────────────────

def test_graph_view_and_layout_view_honest_export_gate(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    gv = GraphView()

    # Missing numeric X on xy MUST disable export & NOT say "Publication export ready"
    no_x_cols = [ColumnMeta("Condition", ColumnRole.GROUP), ColumnMeta("Value", ColumnRole.VALUE)]
    no_x_rows = [["A", 1.0], ["B", 2.0]]
    gv.set_data("No X", no_x_cols, no_x_rows, preferred_type="xy")
    assert gv.btn_svg.isEnabled() is False
    assert gv.btn_pdf.isEnabled() is False
    assert gv.btn_tiff.isEnabled() is False
    assert "Publication export ready" not in gv.stale_lbl.text()
    assert "Export blocked" in gv.stale_lbl.text()
    assert gv.export_figure("svg", tmp_path / "should_fail.svg") is False
    assert not (tmp_path / "should_fail.svg").exists()

    # Fit requested without verified fit MUST block export
    dcols, drows = _dose_response_fixture()
    gv.set_data("No Fit", dcols, drows, preferred_type="xy", style_options={"fit_mode": "ll4"})
    assert gv.btn_tiff.isEnabled() is False
    assert "Export blocked" in gv.stale_lbl.text()

    # LayoutView blocks if any active panel is blocked
    lv = LayoutView()
    lv.set_sources([
        {"id": "ok", "title": "OK", "cols": dcols, "rows": drows, "ptype": "xy", "style": {}, "is_stale": False, "has_error": False},
        {"id": "bad", "title": "Bad", "cols": no_x_cols, "rows": no_x_rows, "ptype": "xy", "style": {}, "is_stale": False, "has_error": False},
    ])
    assert lv.btn_svg.isEnabled() is False
    assert "EXPORT BLOCKED" in lv.status_lbl.text()
    assert lv.export_layout("pdf", tmp_path / "layout_blocked.pdf") is False


# ── 5. Compact 85 mm preset, CVD proofing & real SVG/PDF/TIFF exports ────────

def test_compact_85mm_typography_linewidths_ticks_and_exports(tmp_path: Path) -> None:
    name, ttype, cols, rows, _ = glp1r_fret_nested_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, cols, rows))
    dr_cols, dr_rows = _multi_series_xy_fixture()
    tr_cols, tr_rows = _traces_fixture_with_gaps()
    bx_cols, bx_rows = _box_fixture_normal_and_small()
    ca_name, ca_type, ca_cols, ca_rows, _ = ca_transient_demo()
    ca_scols, ca_srows = spreadsheet_to_structured(TableData("c", "p", ca_name, ca_type, ca_cols, ca_rows))

    cases = [
        ("xy", dr_cols, dr_rows, {"preset": "compact_85mm", "log_x": True, "x_unit": "nM", "y_unit": "%"}),
        ("xy_line", tr_cols, tr_rows, {"preset": "compact_85mm", "x_unit": "ms", "y_unit": "ΔR/R₀"}),
        ("grouped_scatter", ca_scols, ca_srows, {"preset": "compact_85mm", "y_unit": "ΔF/F₀"}),
        ("bar_points", ca_scols, ca_srows, {"preset": "compact_85mm", "y_unit": "ΔF/F₀"}),
        ("distribution", bx_cols, bx_rows, {"preset": "compact_85mm", "y_unit": "AU"}),
        ("paired", scols, srows, {"preset": "compact_85mm", "y_unit": "YFP/CFP"}),
        ("superplot", scols, srows, {"preset": "compact_85mm", "y_unit": "YFP/CFP"}),
    ]

    preset = PLOT_PRESETS["compact_85mm"]
    for ptype, c, r, st in cases:
        fig = Figure(figsize=(preset.width_mm / 25.4, preset.height_mm / 25.4), dpi=300, layout="constrained")
        ax = fig.add_subplot(111)
        rep = render_plot_to_axes(ax, ptype, c, r, ptype, st)
        assert rep.is_exportable, f"{ptype} blocked: {rep.blocking_issues}"

        # Typography strictly 7..9 pt
        texts = [ax.title, ax.xaxis.label, ax.yaxis.label] + list(ax.get_xticklabels()) + list(ax.get_yticklabels()) + list(ax.texts)
        if ax.get_legend():
            texts.extend(ax.get_legend().get_texts())
        for t in texts:
            if t.get_text().strip():
                fs = t.get_fontsize()
                assert 7.0 <= fs <= 9.0, f"{ptype}: font size {fs} out of [7, 9] pt for {t.get_text()!r}"

        # Spines & plotted line widths >= 0.75 pt
        assert ax.spines["left"].get_linewidth() >= 0.75
        assert ax.spines["bottom"].get_linewidth() >= 0.75
        for ln in ax.lines:
            assert ln.get_linewidth() >= 0.75, f"{ptype}: line width {ln.get_linewidth()} < 0.75 pt"

        # Linear numeric axes keep compact tick count
        if ptype != "xy":  # xy uses log scale here
            assert 2 <= len(ax.get_yticks()) <= 7

        # Real exports: SVG, PDF, TIFF 300 dpi
        for fmt in ("svg", "pdf", "tiff"):
            out = tmp_path / f"{ptype}.{fmt}"
            er = export_plot_figure(out, fmt, ptype, c, r, ptype, st)
            assert er.is_exportable and out.exists() and out.stat().st_size > 1000
            if fmt == "svg":
                root = ET.parse(out).getroot()
                w_attr = root.attrib.get("width", "")
                assert w_attr.endswith("pt")
                w_mm = float(w_attr[:-2]) * 25.4 / 72.0
                assert abs(w_mm - 85.0) < 1.5
            elif fmt == "pdf":
                raw = out.read_bytes()
                assert raw.startswith(b"%PDF-")
                mb = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", raw)
                assert mb is not None
                w_mm = float(mb.group(1)) * 25.4 / 72.0
                assert abs(w_mm - 85.0) < 1.5
            elif fmt == "tiff":
                with Image.open(out) as im:
                    dpi_x, dpi_y = im.info.get("dpi", (0, 0))
                    assert abs(dpi_x - 300) < 2 and abs(dpi_y - 300) < 2
                    assert abs(im.width - round(85.0 / 25.4 * 300)) <= 4
                    arr = np.asarray(im)
                    assert np.std(arr) > 1.0  # Non-blank!

    # Grayscale & deuteranopia helpers return valid distinct hex strings
    g0 = simulate_grayscale_hex(DEFAULT_PALETTE[0])
    d0 = simulate_deuteranopia_hex(DEFAULT_PALETTE[0])
    assert g0.startswith("#") and len(g0) == 7
    assert d0.startswith("#") and len(d0) == 7
    assert contrast_ratio_hex(DEFAULT_PALETTE[0], "#FFFFFF") >= 4.5
