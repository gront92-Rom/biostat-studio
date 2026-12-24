"""Tests for the interactive comparison statistics bracket tool (verified + manual).

Never touches user SQLite data (~/.biostat_studio).
"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib
matplotlib.use("Agg")
from matplotlib.figure import Figure
from PySide6.QtWidgets import QApplication

from biostat_studio.core.config import detect_runtime
from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import (
    AnalysisResult,
    AnalysisSpec,
    ColumnMeta,
    ColumnRole,
    TableData,
    TableType,
)
from biostat_studio.core.provenance import canonical_table_sha256
from biostat_studio.ui.comparison_tool import ComparisonBracketsDialog
from biostat_studio.ui.graph_view import GraphView
from biostat_studio.ui.layout_view import LayoutView
from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.plot_engine import (
    PLOT_PRESETS,
    _parse_contrast_pair,
    build_figure_caption,
    export_plot_figure,
    extract_stat_brackets,
    extract_stat_brackets_from_results,
    format_stat_label,
    render_plot_to_axes,
)
from biostat_studio.validation.reference_cases import ca_transient_demo, ct_motion_rm_demo
from biostat_studio.workers.python_runner import run_python_analysis
from biostat_studio.workers.r_runner import run_r_analysis


def _four_group_fixture() -> tuple[list[ColumnMeta], list[list[object]]]:
    cols = [ColumnMeta("Group", ColumnRole.GROUP), ColumnMeta("Value", ColumnRole.VALUE)]
    rows = [
        ["A", 1.0], ["A", 1.1], ["A", 0.95], ["A", 1.05],
        ["B", 1.6], ["B", 1.7], ["B", 1.55], ["B", 1.65],
        ["C", 1.2], ["C", 1.25], ["C", 1.15], ["C", 1.3],
        ["D", 2.3], ["D", 2.4], ["D", 2.25], ["D", 2.35],
    ]
    return cols, rows


def test_parse_contrast_pair_handles_emmeans_parentheses() -> None:
    assert _parse_contrast_pair("Control - (Exendin-4)") == ("Control", "Exendin-4")
    assert _parse_contrast_pair("(Exendin-4) - ISO") == ("Exendin-4", "ISO")
    assert _parse_contrast_pair("A vs B") == ("A", "B")
    assert _parse_contrast_pair("Same vs Same") is None


def test_extract_stat_brackets_python_methods() -> None:
    # Two-group fixture for t-test / Mann-Whitney
    cols2 = [ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    rows2 = [["Ctrl", 1.0], ["Ctrl", 1.1], ["Ctrl", 0.9], ["Drug", 2.0], ["Drug", 2.2], ["Drug", 2.1]]
    sha2 = canonical_table_sha256(cols2, rows2)
    for m_id in ("ttest_independent", "mann_whitney"):
        sp = AnalysisSpec("a", "p", "t", m_id, m_id, "python_scipy", {"value_col": "Y", "group_col": "G"})
        res = run_python_analysis(sp, cols2, rows2, 1, sha2)
        assert res.status == "ok", res.error_message
        brs = extract_stat_brackets(res)
        assert len(brs) == 1 and brs[0]["source"] == "verified"
        assert {brs[0]["g1"], brs[0]["g2"]} == {"Ctrl", "Drug"}

    # Paired fixture
    pcols = [ColumnMeta("S", ColumnRole.SUBJECT), ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    prows = [["M1", "Pre", 1.0], ["M1", "Post", 2.0], ["M2", "Pre", 1.1], ["M2", "Post", 2.1], ["M3", "Pre", 0.9], ["M3", "Post", 1.9], ["M4", "Pre", 1.0], ["M4", "Post", 2.2]]
    psha = canonical_table_sha256(pcols, prows)
    for m_id in ("ttest_paired", "wilcoxon_signed_rank"):
        sp = AnalysisSpec("ap", "p", "t", m_id, m_id, "python_scipy", {"value_col": "Y", "group_col": "G", "subject_col": "S"})
        res = run_python_analysis(sp, pcols, prows, 1, psha)
        assert res.status == "ok", res.error_message
        brs = extract_stat_brackets(res)
        assert len(brs) == 1 and {brs[0]["g1"], brs[0]["g2"]} == {"Pre", "Post"}

    # One-way ANOVA Tukey & Welch post-hoc
    name, ttype, cols, rows, _ = ca_transient_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, cols, rows))
    sha_ca = canonical_table_sha256(scols, srows)
    for padj in ("tukey", "holm"):
        sp = AnalysisSpec(f"an_{padj}", "p", "t", "ANOVA", "one_way_anova", "python_statsmodels", {"value_col": "Value", "group_col": "Condition"}, {"ss_type": 3, "p_adjust": padj})
        res = run_python_analysis(sp, scols, srows, 1, sha_ca)
        assert res.status == "ok", res.error_message
        brs = extract_stat_brackets(res)
        assert len(brs) == 3

    # Deduplication across multiple results
    r_fake = AnalysisResult(
        "run_em", "an_em", "t", 1, "sha", "ok", "r_lme4", "R 4.6", "mixed_effects",
        "2026-12-23T00:00:00Z", 12.0,
        summary_tables=[{
            "title": "emmeans post-hoc (holm)",
            "rows": [
                {"contrast": "Control - (Exendin-4)", "p.value": 0.0021},
                {"contrast": "(Exendin-4) - ISO", "p.value": 0.045},
            ],
        }],
    )
    agg = extract_stat_brackets_from_results([r_fake, r_fake])
    assert len(agg) == 2
    assert agg[0]["g1"] == "Control" and agg[0]["g2"] == "Exendin-4"


def test_extract_stat_brackets_live_r_if_available() -> None:
    rt = detect_runtime()
    if not rt.rscript_exe:
        return
    cols2 = [ColumnMeta("G", ColumnRole.GROUP), ColumnMeta("Y", ColumnRole.VALUE)]
    rows2 = [["Ctrl", 1.0], ["Ctrl", 1.2], ["Ctrl", 0.9], ["Drug", 2.1], ["Drug", 2.3], ["Drug", 2.0]]
    sp_t = AnalysisSpec("rt", "p", "t", "R t", "ttest_independent", "r_stats", {"value_col": "Y", "group_col": "G"})
    res_t = run_r_analysis(sp_t, cols2, rows2, 1, canonical_table_sha256(cols2, rows2), rt.rscript_exe)
    assert res_t.status == "ok", res_t.error_message
    br_t = extract_stat_brackets(res_t)
    assert len(br_t) == 1 and {br_t[0]["g1"], br_t[0]["g2"]} == {"Ctrl", "Drug"}

    name, ttype, cols, rows, _ = ca_transient_demo()
    scols, srows = spreadsheet_to_structured(TableData("t", "p", name, ttype, cols, rows))
    sp_a = AnalysisSpec("ra", "p", "t", "R ANOVA", "one_way_anova", "r_afex_car", {"value_col": "Value", "group_col": "Condition"}, {"ss_type": 3, "p_adjust": "tukey"})
    res_a = run_r_analysis(sp_a, scols, srows, 1, canonical_table_sha256(scols, srows), rt.rscript_exe)
    assert res_a.status == "ok", res_a.error_message
    br_a = extract_stat_brackets(res_a)
    assert len(br_a) == 3
    assert any("Exendin-4" in (b["g1"], b["g2"]) for b in br_a)

    cname, ctype, ccols, crows, _ = ct_motion_rm_demo()
    csc, csr = spreadsheet_to_structured(TableData("ct", "p", cname, ctype, ccols, crows))
    sp_m = AnalysisSpec("rm", "p", "ct", "R LMM", "mixed_effects", "r_lme4", {"value_col": "Strain", "group_col": "Phase", "subject_col": "Patient"}, {"reml": True, "ddf_method": "Satterthwaite", "p_adjust": "holm"})
    res_m = run_r_analysis(sp_m, csc, csr, 1, canonical_table_sha256(csc, csr), rt.rscript_exe)
    assert res_m.status == "ok", res_m.error_message
    assert len(extract_stat_brackets(res_m)) == 3


def test_smart_non_overlapping_tiering_formats_hide_ns_and_85mm_rules() -> None:
    cols, rows = _four_group_fixture()
    anns = [
        {"id": "1", "g1": "A", "g2": "B", "source": "manual", "p": 0.002, "label": "", "tier": None, "y_offset": 0.0, "visible": True},
        {"id": "2", "g1": "C", "g2": "D", "source": "manual", "p": 0.0005, "label": "", "tier": None, "y_offset": 0.0, "visible": True},
        {"id": "3", "g1": "A", "g2": "C", "source": "manual", "p": 0.42, "label": "", "tier": None, "y_offset": 0.0, "visible": True},
        {"id": "4", "g1": "A", "g2": "D", "source": "manual", "p": 0.00001, "label": "", "tier": None, "y_offset": 0.0, "visible": True},
    ]
    preset = PLOT_PRESETS["compact_85mm"]
    fig = Figure(figsize=(preset.width_mm / 25.4, preset.height_mm / 25.4), dpi=300, layout="constrained")
    ax = fig.add_subplot(111)
    rep = render_plot_to_axes(
        ax,
        "4-group",
        cols,
        rows,
        "grouped_scatter",
        {"preset": "compact_85mm", "show_brackets": True, "stat_annotations": anns, "bracket_format": "stars", "bracket_line_style": "line"},
    )
    assert rep.status == "warning"
    assert any("manual comparison" in w for w in rep.warnings)
    tiers = rep.metadata["bracket_tiers"]
    # Non-overlapping adjacent pairs A–B and C–D MUST share tier 0!
    assert tiers["A vs B"] == 0 and tiers["C vs D"] == 0
    assert tiers["A vs C"] == 1
    assert tiers["A vs D"] == 2
    # Check 85mm font size & line width compliance
    for t in ax.texts:
        assert 7.0 <= t.get_fontsize() <= 9.0
    for ln in ax.lines:
        assert ln.get_linewidth() >= 0.75
    cap = build_figure_caption("4-group", cols, rows, "grouped_scatter", {"preset": "compact_85mm"}, report=rep)
    assert "4 manual" in cap

    # hide_ns filters out A–C (p=0.42)
    ax2 = Figure().add_subplot(111)
    rep2 = render_plot_to_axes(
        ax2,
        "Hide ns",
        cols,
        rows,
        "bar_points",
        {"preset": "compact_85mm", "show_brackets": True, "stat_annotations": anns, "bracket_hide_ns": True, "bracket_format": "compact_p"},
    )
    assert rep2.metadata["n_brackets_drawn"] == 3
    assert format_stat_label(p=0.0042, fmt="stars") == "**"
    assert format_stat_label(p=0.0042, fmt="p_value") == "p = 0.004"
    assert format_stat_label(p=0.0042, fmt="compact_p") == "p=0.004"
    assert format_stat_label(p=0.0042, fmt="stars_p") == "** (p=0.004)"


def test_stale_verified_bracket_hidden_with_warning() -> None:
    cols, rows = _four_group_fixture()
    anns = [
        {"id": "v1", "g1": "A", "g2": "B", "source": "verified", "p": 0.001, "label": "", "run_id": "run_old_stale", "visible": True},
    ]
    ax = Figure().add_subplot(111)
    rep = render_plot_to_axes(
        ax,
        "Stale guard",
        cols,
        rows,
        "grouped_scatter",
        {"show_brackets": True, "stat_annotations": anns},
        stat_brackets=[],  # stale -> empty verified pool!
    )
    assert rep.metadata["n_brackets_drawn"] == 0
    assert any("stale or unavailable" in w for w in rep.warnings)


def test_interactive_graphview_draw_mode_persistence_and_exports(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "brk_ui.sqlite")
    ca_tbl = win.db.list_tables(win.project_id)[0]
    win._load_table(ca_tbl["table_id"])

    # Run real ANOVA
    spec = win.db.save_analysis_spec(
        AnalysisSpec("", win.project_id, ca_tbl["table_id"], "ANOVA", "one_way_anova", "python_statsmodels", {"value_col": "Value", "group_col": "Condition"}, {"ss_type": 3, "p_adjust": "tukey"})
    )
    win._execute_and_show(spec)
    win._create_graph_from_active()
    gp_id = win._active_graph_id
    assert gp_id is not None

    gv = win.graph_view
    # Interactive draw mode: click Control -> Exendin-4 auto-attaches verified bracket
    gv.set_draw_bracket_mode(True)
    assert gv._draw_bracket_mode is True
    assert gv.handle_group_click("Control", auto_dialog=False) is None
    added = gv.handle_group_click("Exendin-4", auto_dialog=False)
    assert added is not None and added["source"] == "verified"
    gv.set_draw_bracket_mode(False)

    # Import remaining verified brackets
    n_extra = gv.import_verified_brackets(significant_only=True)
    assert n_extra >= 1
    assert gv._last_report is not None and gv._last_report.metadata["n_verified_brackets"] >= 2

    # Add explicit manual comparison bracket and verify persistence across reload
    gv.add_comparison_bracket("Control", "ISO", label="custom*", source="manual", tier=2, y_offset=0.05)
    app.processEvents()
    saved_gp = win.db.get_graph(gp_id)
    assert len(saved_gp.options.get("stat_annotations", [])) >= 3

    # Reopen from DB -> annotations preserved!
    win._open_graph(gp_id)
    assert len(win.graph_view._stat_annotations) == len(saved_gp.options["stat_annotations"])

    # Dialog programmatic roundtrip
    dlg = ComparisonBracketsDialog(
        win.graph_view._plotted_groups,
        win.graph_view._stat_annotations,
        win.graph_view._stat_brackets,
        options=win.graph_view.get_style(),
    )
    assert dlg.table.rowCount() == len(win.graph_view._stat_annotations)
    dlg.close()

    # Export SVG/PDF/PNG/TIFF with brackets drawn
    for fmt in ("svg", "pdf", "png", "tiff"):
        out = tmp_path / f"with_brackets.{fmt}"
        assert win.graph_view.export_figure(fmt, out) is True
        assert out.exists() and out.stat().st_size > 1000

    # LayoutView renders saved brackets cleanly too
    win._refresh_layout_sources()
    assert win.layout_view.export_layout("pdf", tmp_path / "layout_with_brackets.pdf") is True
    win.close()
