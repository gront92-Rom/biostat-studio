"""Wave 2 tests: S10.4 Hierarchical SuperPlots, S10.5 Layout Composer, and S10.6 Cardiac Physiology Toolkit.

Uses exclusively isolated tmp_path SQLite databases; never touches ~/.biostat_studio.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib
matplotlib.use("Agg")
import numpy as np
from matplotlib.figure import Figure
from matplotlib.patches import Ellipse
from PySide6.QtWidgets import QApplication

from biostat_studio.api import BioStatService
from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import ColumnMeta, ColumnRole, TableData, TableType
from biostat_studio.mcp_server import TOOLS
from biostat_studio.ui.graph_view import GraphView
from biostat_studio.ui.layout_view import LayoutView
from biostat_studio.ui.plot_engine import (
    LAYOUT_TEMPLATES,
    PLOT_TYPE_ITEMS,
    _beeswarm_offsets,
    audit_figure_quality,
    audit_layout_quality,
    build_figure_caption,
    build_layout_caption,
    export_layout_figure,
    render_layout_figure,
    render_plot_to_axes,
    verify_exported_file,
)
from biostat_studio.validation.reference_cases import (
    ca_sparks_count_demo,
    ct_motion_rm_demo,
    glp1r_fret_nested_demo,
)


def _ct_structured() -> tuple[str, list[ColumnMeta], list[list[object]]]:
    name, ttype, cols, rows, _ = ct_motion_rm_demo()
    scols, srows = spreadsheet_to_structured(TableData("ct", "p", name, ttype, cols, rows))
    return name, scols, srows


def _kinetic_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [
        ColumnMeta("Time_ms", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Group", ColumnRole.GROUP),
        ColumnMeta("Cell", ColumnRole.SUBUNIT),
        ColumnMeta("dF_F0", ColumnRole.VALUE),
    ]
    rows: list[list[object]] = []
    ts = np.linspace(0.0, 500.0, 41)
    for grp, amp, tau in (("Control", 1.2, 130.0), ("ISO", 2.4, 85.0)):
        for ci, scale in enumerate((0.88, 1.0, 1.12)):
            for t in ts:
                y = 1.0 + amp * scale * (1.0 - math.exp(-t / 18.0)) * math.exp(-t / tau)
                rows.append([float(t), grp, f"{grp}_c{ci}", round(y, 4)])
    return cols, rows


def _bland_altman_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [
        ColumnMeta("Echo_Strain", ColumnRole.VALUE),
        ColumnMeta("CT_Strain", ColumnRole.VALUE),
    ]
    data = [
        (18.0, 19.2), (20.5, 21.4), (22.0, 23.1), (25.0, 25.8),
        (15.2, 16.0), (28.1, 29.0), (19.6, 20.1), (23.4, 24.9),
    ]
    return cols, [[a, b] for a, b in data]


def _poincare_fixture_with_gap() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [
        ColumnMeta("Beat", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("RR_ms", ColumnRole.VALUE),
    ]
    vals = [800, 820, 790, 830, 780, 840, None, 810, 805, 815, 795, 825, 785]
    return cols, [[i + 1, v] for i, v in enumerate(vals)]


def _restitution_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [
        ColumnMeta("Heart", ColumnRole.SUBJECT),
        ColumnMeta("Group", ColumnRole.GROUP),
        ColumnMeta("DI_ms", ColumnRole.TIME_OR_DOSE),
        ColumnMeta("APD80_ms", ColumnRole.VALUE),
    ]
    rows: list[list[object]] = []
    for grp, shift in (("WT", 0.0), ("Cav3-KO", 18.0)):
        for h_i, h_off in enumerate((-3.0, 0.0, 3.0)):
            for di in (40.0, 70.0, 110.0, 160.0, 230.0, 320.0):
                apd = 95.0 + shift + 85.0 * (1.0 - math.exp(-di / 85.0)) + h_off
                rows.append([f"{grp}_H{h_i + 1}", grp, di, round(apd, 2)])
    return cols, rows


# ── S10.4 Hierarchical Data Visualization ────────────────────────────────────

def test_s10_4_beeswarm_violin_icc_imbalance_and_split_col() -> None:
    # Deterministic non-overlapping beeswarm offsets
    ys = np.array([10.0, 10.0, 10.0, 10.0, 15.0, 20.0])
    offs = _beeswarm_offsets(ys, max_half_width=0.11)
    assert len(offs) == len(ys)
    assert np.all(np.abs(offs) <= 0.11 + 1e-9)
    assert len(set(round(float(x), 5) for x in offs[:4])) == 4

    # Beeswarm & violin SuperPlot with ICC metadata
    name, scols, srows = _ct_structured()
    fig = Figure(figsize=(90.0 / 25.4, 62.0 / 25.4), layout="constrained")
    ax = fig.add_subplot(111)
    rep = render_plot_to_axes(
        ax,
        name,
        scols,
        srows,
        "superplot",
        style={"preset": "journal_90mm", "superplot_obs_layout": "violin", "superplot_center": "median", "error_bars": "iqr", "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"},
    )
    assert rep.is_exportable
    hier = rep.metadata.get("hierarchy")
    assert hier is not None and hier["n_units"] == 3 and hier["n_obs"] == 18
    assert hier["icc"] is not None and 0.0 <= hier["icc"] <= 1.0
    assert len(ax.collections) >= 3  # includes half-violin PolyCollection
    cap = build_figure_caption(name, scols, srows, "superplot", style={"preset": "journal_90mm"}, report=rep)
    assert "ICC =" in cap

    # Two-factor split_col (Phase × Region)
    fig_sp = Figure(figsize=(120.0 / 25.4, 78.0 / 25.4), layout="constrained")
    ax_sp = fig_sp.add_subplot(111)
    rep_sp = render_plot_to_axes(
        ax_sp,
        name,
        scols,
        srows,
        "superplot",
        style={"preset": "journal_120mm", "split_col": "Region", "superplot_obs_layout": "beeswarm", "connect_units": True, "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"},
    )
    assert rep_sp.is_exportable
    assert rep_sp.metadata["split_col"] == "Region"
    assert set(rep_sp.metadata["split_levels"]) == {"Roof", "Posterior"}

    # Imbalance warning (>= 3x max/min obs per unit)
    imb_cols = [ColumnMeta("Animal", ColumnRole.SUBJECT), ColumnMeta("Group", ColumnRole.GROUP), ColumnMeta("Val", ColumnRole.VALUE)]
    imb_rows = [["M1", "A", float(i)] for i in range(9)] + [["M2", "A", 1.0], ["M2", "A", 2.0]] + [["M3", "B", 5.0], ["M3", "B", 6.0]]
    rep_imb = render_plot_to_axes(Figure().add_subplot(111), "Imbalanced", imb_cols, imb_rows, "superplot", style={"preset": "journal_90mm"})
    assert any("Unbalanced replicates" in w for w in rep_imb.warnings)


# ── S10.6 Cardiac Physiology Toolkit ─────────────────────────────────────────

def test_s10_6_kinetic_trace_lscale_pacing_and_drug_bar() -> None:
    cols, rows = _kinetic_fixture()
    fig = Figure(figsize=(120.0 / 25.4, 78.0 / 25.4), layout="constrained")
    ax = fig.add_subplot(111)
    rep = render_plot_to_axes(
        ax,
        "Ca²⁺ transient kinetics",
        cols,
        rows,
        "kinetic_trace",
        style={
            "preset": "journal_120mm",
            "x_unit": "ms",
            "y_unit": "ΔF/F₀",
            "error_bars": "sem",
            "show_individual_traces": True,
            "scale_bar_mode": True,
            "pacing_hz": 2.0,
            "drug_label": "ISO",
            "drug_start": 100.0,
            "drug_end": 350.0,
            "show_title": False,
        },
    )
    assert rep.is_exportable, rep.blocking_issues
    assert rep.metadata["scale_bar_mode"] is True
    assert rep.metadata["n_traces"] == 6
    assert rep.metadata["drug_perfusion"]["label"] == "ISO"
    assert rep.metadata["pacing_events"] >= 1
    assert all(not ax.spines[s].get_visible() for s in ("left", "bottom", "top", "right"))

    aud = audit_figure_quality("Ca²⁺ kinetics", cols, rows, "kinetic_trace", style={"preset": "journal_120mm", "x_unit": "ms", "y_unit": "ΔF/F₀", "scale_bar_mode": True, "show_title": False})
    assert aud["overall_status"] == "pass", aud["checks"]


def test_s10_6_spark_rate_preserves_zero_cells_and_blocks_missing_offset() -> None:
    name, ttype, cols, rows, _ = ca_sparks_count_demo()
    scols, srows = spreadsheet_to_structured(TableData("sp", "p", name, ttype, cols, rows))

    fig = Figure(figsize=(90.0 / 25.4, 62.0 / 25.4), layout="constrained")
    ax = fig.add_subplot(111)
    rep = render_plot_to_axes(ax, name, scols, srows, "spark_rate", style={"preset": "journal_90mm", "error_bars": "sem", "show_title": False})
    assert rep.is_exportable, rep.blocking_issues
    assert rep.metadata["n_zero_cells"] == 1
    assert rep.metadata["n_obs"] == 10
    assert rep.metadata["offset_col"] == "Exposure_100um_s"
    # Verify exact exposure-weighted rate for M1 (Control): (2+0+3) / (1.0+1.2+1.5) = 5 / 3.7
    m1_expected = 5.0 / 3.7
    dia_ys = [float(p.get_offsets()[0, 1]) for p in ax.collections if len(p.get_offsets()) == 1]
    assert any(abs(y - m1_expected) < 1e-6 for y in dia_ys), f"Expected M1 rate {m1_expected:.4f} in {dia_ys}"

    # Missing OFFSET must block honestly (no silent /1!)
    no_off_cols = [ColumnMeta("Group", ColumnRole.GROUP), ColumnMeta("Sparks", ColumnRole.VALUE)]
    rep_bad = render_plot_to_axes(Figure().add_subplot(111), "No offset", no_off_cols, [["Ctrl", 3], ["ISO", 8]], "spark_rate")
    assert not rep_bad.is_exportable


def test_s10_6_bland_altman_poincare_and_restitution() -> None:
    # 1. Bland-Altman exact math
    ba_cols, ba_rows = _bland_altman_fixture()
    fig_ba = Figure(figsize=(90.0 / 25.4, 62.0 / 25.4), layout="constrained")
    rep_ba = render_plot_to_axes(fig_ba.add_subplot(111), "BA", ba_cols, ba_rows, "bland_altman", style={"preset": "journal_90mm", "y_unit": "%", "show_title": False})
    assert rep_ba.is_exportable
    diffs = np.array([b - a for a, b in ba_rows], dtype=float)
    exp_bias = float(np.mean(diffs))
    exp_sd = float(np.std(diffs, ddof=1))
    assert math.isclose(rep_ba.metadata["bias"], exp_bias, rel_tol=1e-5, abs_tol=1e-5)
    assert math.isclose(rep_ba.metadata["loa_high"], exp_bias + 1.96 * exp_sd, rel_tol=1e-5, abs_tol=1e-5)
    assert math.isclose(rep_ba.metadata["loa_low"], exp_bias - 1.96 * exp_sd, rel_tol=1e-5, abs_tol=1e-5)
    # < 3 pairs blocks cleanly
    rep_ba_bad = render_plot_to_axes(Figure().add_subplot(111), "BA2", ba_cols, ba_rows[:2], "bland_altman")
    assert not rep_ba_bad.is_exportable

    # 2. Poincaré exact SD1/SD2 and NaN gap protection
    p_cols, p_rows = _poincare_fixture_with_gap()
    fig_p = Figure(figsize=(90.0 / 25.4, 62.0 / 25.4), layout="constrained")
    ax_p = fig_p.add_subplot(111)
    rep_p = render_plot_to_axes(ax_p, "Poincaré", p_cols, p_rows, "poincare", style={"preset": "journal_90mm", "y_unit": "ms", "show_title": False})
    assert rep_p.is_exportable
    # Sequence length 13 with 1 None at index 6 -> 10 valid consecutive pairs (indices 0..4 and 7..11), 2 pairs skipped around gap
    assert rep_p.metadata["n_pairs"] == 10
    assert rep_p.metadata["n_gaps_skipped"] == 2
    assert any(isinstance(ptch, Ellipse) for ptch in ax_p.patches)
    raw = [r[1] for r in p_rows]
    xn = np.array([raw[i] for i in range(len(raw) - 1) if raw[i] is not None and raw[i + 1] is not None], dtype=float)
    yn1 = np.array([raw[i + 1] for i in range(len(raw) - 1) if raw[i] is not None and raw[i + 1] is not None], dtype=float)
    exp_sd1 = float(np.std(yn1 - xn, ddof=1) / math.sqrt(2.0))
    exp_sd2 = float(np.std(yn1 + xn, ddof=1) / math.sqrt(2.0))
    assert math.isclose(rep_p.metadata["sd1"], exp_sd1, rel_tol=1e-4)
    assert math.isclose(rep_p.metadata["sd2"], exp_sd2, rel_tol=1e-4)

    # 3. Restitution curve + Slope=1 tangent
    r_cols, r_rows = _restitution_fixture()
    fig_r = Figure(figsize=(120.0 / 25.4, 78.0 / 25.4), layout="constrained")
    rep_r = render_plot_to_axes(fig_r.add_subplot(111), "Restitution", r_cols, r_rows, "restitution", style={"preset": "journal_120mm", "x_unit": "ms", "y_unit": "ms", "restitution_show_slope1": True, "show_title": False})
    assert rep_r.is_exportable
    assert rep_r.metadata["slope1_reference"] is True
    assert rep_r.metadata["max_slope"] is not None and rep_r.metadata["max_slope"] > 0.2
    assert rep_r.metadata["n_units"] == 6


# ── S10.5 Layout Composer + GUI/Service/CLI/MCP parity ───────────────────────

def test_s10_5_layout_templates_presets_caption_and_cli_gui_mcp(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert len(TOOLS) == 17  # Locked MCP tool count!
    assert len(PLOT_TYPE_ITEMS) == 7  # Locked v0.4 core plot type count!

    name, scols, srows = _ct_structured()
    k_cols, k_rows = _kinetic_fixture()
    sp_name, sp_t, sp_c, sp_r, _ = ca_sparks_count_demo()
    sp_sc, sp_sr = spreadsheet_to_structured(TableData("sp", "p", sp_name, sp_t, sp_c, sp_r))
    ba_cols, ba_rows = _bland_altman_fixture()

    panels = [
        {"id": "p1", "title": "Kinetics", "cols": k_cols, "rows": k_rows, "ptype": "kinetic_trace", "style": {"x_unit": "ms", "y_unit": "ΔF/F₀", "drug_label": "ISO", "drug_start": 100, "drug_end": 350}},
        {"id": "p2", "title": "Atrial strain", "cols": scols, "rows": srows, "ptype": "superplot", "style": {"ylabel": "Atrial strain", "y_unit": "%"}},
        {"id": "p3", "title": "Sparks", "cols": sp_sc, "rows": sp_sr, "ptype": "spark_rate", "style": {}},
        {"id": "p4", "title": "Agreement", "cols": ba_cols, "rows": ba_rows, "ptype": "bland_altman", "style": {"y_unit": "%"}},
    ]

    # Asymmetric top_wide_bottom_2 in Nature 89/183 mm mode
    assert "top_wide_bottom_2" in LAYOUT_TEMPLATES
    lopts = {"template": "top_wide_bottom_2", "style_preset": "nature_89mm", "hide_panel_titles": True}
    out_pdf = tmp_path / "lay_nat.pdf"
    res = export_layout_figure(out_pdf, "pdf", (2, 2), panels[:3], layout_options=lopts)
    assert res["export_verification"]["verified"] is True
    assert res["width_mm"] == 183.0
    assert "(a)" in res["layout_caption"] and "(b)" in res["layout_caption"] and "(c)" in res["layout_caption"]

    # Large Text 14-16 pt multi-panel layout enforces >= 14 pt everywhere
    aud14 = audit_layout_quality((1, 2), panels[:2], layout_options={"template": "grid_1x2", "style_preset": "legible_14_16pt", "hide_panel_titles": True})
    assert aud14["typography"]["min_pt"] >= 14.0, aud14["typography"]
    assert aud14["overall_status"] in ("pass", "warning"), aud14["checks"]

    # Service + CLI round-trip with layout options
    db_path = tmp_path / "w2.sqlite"
    with BioStatService(db_path, seed_if_empty=False) as svc:
        m = svc.list_methods()
        assert len(m["plot_types"]) == 12
        assert len(m["layout_templates"]) >= 10
        t1 = svc.import_data(name="CT", columns=[c.to_dict() for c in scols], rows=srows, table_type="repeated_measures")["table_id"]
        g1 = svc.create_graph(t1, name="CT Fig", graph_type="superplot", options={"preset": "nature_89mm", "superplot_obs_layout": "beeswarm", "ylabel": "Strain", "y_unit": "%"})["graph_id"]
        t_sp = svc.import_data(name="Sparks", columns=[c.to_dict() for c in sp_sc], rows=sp_sr, table_type="nested")["table_id"]
        rec_sp = svc.recommend_analysis(t_sp)
        assert rec_sp["recommendations"][0]["recommended_cardiac_plot"] == "spark_rate"

    cli_out = subprocess.run(
        [sys.executable, "-m", "biostat_studio.cli", "--db", str(db_path), "layout-create", "--name", "Nature Fig", "--panels", json.dumps([f"graph:{g1}", t_sp]), "--grid", "1x2", "--options", json.dumps({"template": "grid_1x2", "style_preset": "nature_89mm", "panel_case": "lower", "hide_panel_titles": True})],
        capture_output=True, text=True, check=True,
    )
    lay_obj = json.loads(cli_out.stdout)
    assert lay_obj["options"]["style_preset"] == "nature_89mm"

    # GUI GraphView companion toolkit_combo keeps plot_type strictly at 7
    gv = GraphView()
    assert gv.plot_type.count() == 7
    assert gv.toolkit_combo.count() == 6  # Standard + 5 cardiac
    gv.set_data("BA", ba_cols, ba_rows, preferred_type="bland_altman")
    assert gv.current_plot_type() == "bland_altman"
    gv.set_data("CT", scols, srows, preferred_type="superplot")
    assert gv.current_plot_type() == "superplot"
    gv.close()

    lv = LayoutView()
    lv.set_sources(panels)
    assert len(lv._combos) == 6
    lv.close()
