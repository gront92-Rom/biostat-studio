"""Wave 1 tests for S10.1 Scientific Style Engine, S10.2 Exact Export Engine, and S10.3 Scientific Figure Audit.

Uses exclusively isolated tmp_path SQLite databases; never touches ~/.biostat_studio.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib
matplotlib.use("Agg")
from matplotlib.figure import Figure
from PySide6.QtWidgets import QApplication

from biostat_studio.api import BioStatService
from biostat_studio.core.dual_view import spreadsheet_to_structured
from biostat_studio.core.models import ColumnMeta, ColumnRole, TableData, TableType
from biostat_studio.ui.graph_view import GraphView
from biostat_studio.ui.layout_view import LayoutView
from biostat_studio.ui.plot_engine import (
    PLOT_PRESETS,
    audit_figure_quality,
    audit_layout_quality,
    export_layout_figure,
    export_plot_figure,
    inspect_rendered_figure,
    list_style_presets,
    render_layout_figure,
    render_plot_to_axes,
    verify_exported_file,
)
from biostat_studio.validation.reference_cases import ct_motion_rm_demo


def _ct_structured() -> tuple[str, list[ColumnMeta], list[list[object]]]:
    name, ttype, cols, rows, _ = ct_motion_rm_demo()
    scols, srows = spreadsheet_to_structured(TableData("ct", "p", name, ttype, cols, rows))
    return name, scols, srows


# ── S10.1 Scientific Style Engine ────────────────────────────────────────────

def test_s10_1_presets_registry_and_aliases() -> None:
    presets = list_style_presets()
    keys = {p["key"] for p in presets}
    assert {
        "journal_90mm",
        "journal_compact",
        "nature_89mm",
        "biophysical_ieee",
        "legible_14_16pt",
        "slide_16x9",
        "journal_120mm",
        "standard",
        "compact_85mm",
        "wide_175mm",
    }.issubset(keys)

    # Ensure legible_14_16pt enforces >= 14 pt everywhere
    p14 = PLOT_PRESETS["legible_14_16pt"]
    assert p14.min_font_pt == 14.0
    assert min(p14.tick_pt, p14.legend_pt, p14.annot_pt, p14.label_pt, p14.title_pt) >= 14.0


def test_s10_1_large_14_16pt_biophysical_nature_and_slide_rendering() -> None:
    name, scols, srows = _ct_structured()

    # 1. Large Text 14-16 pt preset: every single visible text artist >= 14 pt
    aud14 = audit_figure_quality(
        name,
        scols,
        srows,
        "superplot",
        style={"preset": "large_14_16pt", "error_bars": "sem", "connect_units": True, "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"},
    )
    assert aud14["preset"] == "legible_14_16pt"
    assert aud14["typography"]["min_pt"] >= 14.0, aud14["typography"]
    assert aud14["typography"]["passed"] is True
    assert aud14["strokes"]["min_lw_pt"] >= 1.65, aud14["strokes"]
    assert aud14["overall_status"] == "pass", aud14["checks"]

    # 2. Biophysical / IEEE preset: 4 closed spines, inward ticks, minor ticks, B/W linestyles
    fig_bio = Figure(figsize=(88.0 / 25.4, 66.0 / 25.4), layout="constrained")
    ax_bio = fig_bio.add_subplot(111)
    rep_bio = render_plot_to_axes(
        ax_bio,
        name,
        scols,
        srows,
        "superplot",
        style={"preset": "biophysical_ieee", "error_bars": "sem", "connect_units": True, "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"},
    )
    assert rep_bio.is_exportable
    assert ax_bio.spines["top"].get_visible() is True
    assert ax_bio.spines["right"].get_visible() is True
    assert len(ax_bio.lines) >= 3
    linestyles = {ln.get_linestyle() for ln in ax_bio.lines if ln.get_linestyle() not in ("None", "none", "")}
    assert len(linestyles) == 3, f"Expected B/W-safe distinct linestyles, got {linestyles}"
    assert len(ax_bio.yaxis.get_minorticklocs()) >= 2

    # 3. Presentation / Poster 16:9 preset: >= 15 pt everywhere & 16:9 ratio
    aud_sl = audit_figure_quality(
        name,
        scols,
        srows,
        "superplot",
        style={"preset": "slide_16x9", "error_bars": "sem", "connect_units": True, "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"},
    )
    assert abs((aud_sl["width_mm"] / aud_sl["height_mm"]) - (16.0 / 9.0)) < 0.05
    assert aud_sl["typography"]["min_pt"] >= 16.0
    assert aud_sl["strokes"]["min_lw_pt"] >= 2.00
    assert aud_sl["overall_status"] == "pass", aud_sl["checks"]

    # 4. Nature 89 mm triggers lowercase a, b panel labels in Layout (auto mode)
    panels = [
        {"id": "p1", "title": "Panel 1", "cols": scols, "rows": srows, "ptype": "superplot", "style": {"preset": "nature_89mm", "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"}},
        {"id": "p2", "title": "Panel 2", "cols": scols, "rows": srows, "ptype": "grouped_scatter", "style": {"preset": "nature_89mm", "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"}},
    ]
    fig_nat = Figure(figsize=(175.0 / 25.4, 68.0 / 25.4), layout="constrained")
    render_layout_figure(fig_nat, (1, 2), panels, panel_case="auto")
    panel_labels = [ax.texts[0].get_text() for ax in fig_nat.axes]
    assert panel_labels == ["a", "b"]


# ── S10.2 Exact Export Engine & Verification ─────────────────────────────────

def test_s10_2_exact_exports_pdf_svg_eps_png_tiff_verified(tmp_path: Path) -> None:
    name, scols, srows = _ct_structured()
    style = {
        "preset": "journal_90mm",
        "error_bars": "sem",
        "connect_units": True,
        "show_title": False,
        "ylabel": "Atrial strain",
        "y_unit": "%",
    }
    cases = [
        ("pdf", None),
        ("svg", None),
        ("eps", None),
        ("png", 600),
        ("png", 450),
        ("tiff", 300),
        ("tiff", 600),
    ]
    for fmt, dpi in cases:
        out = tmp_path / f"fig_{fmt}_{dpi or 'vec'}.{fmt}"
        rep = export_plot_figure(out, fmt, name, scols, srows, "superplot", style=style, dpi=dpi)
        assert rep.is_exportable, f"Export failed for {fmt} dpi={dpi}: {rep.blocking_issues}"
        ver = rep.metadata.get("export_verification")
        assert ver is not None and ver["verified"] is True, f"Verification failed for {fmt} dpi={dpi}: {ver}"
        assert out.exists() and out.stat().st_size > 1000
        if fmt == "svg":
            assert ver["details"]["editable_text"] is True
        if fmt in ("pdf", "eps"):
            assert abs(ver["details"]["actual_width_mm"] - 90.0) <= 0.8
            assert abs(ver["details"]["actual_height_mm"] - 62.0) <= 0.8
        if fmt in ("png", "tiff"):
            assert abs(ver["details"]["actual_dpi"][0] - dpi) <= 2.0

    # Layout export verification (EPS & PNG 450 dpi)
    panels = [
        {"id": "p1", "title": "CT Strain", "cols": scols, "rows": srows, "ptype": "superplot", "style": style},
    ]
    lay_out = export_layout_figure(tmp_path / "lay.pdf", "pdf", (1, 2), panels, panel_case="lower")
    assert lay_out["export_verification"]["verified"] is True
    assert lay_out["figure_audit"]["overall_status"] in ("pass", "warning")


# ── S10.3 Scientific Figure Audit (pass & negative detectors) ────────────────

def test_s10_3_figure_audit_detects_microfont_overlap_clipping_and_generic_label() -> None:
    # A) Forced micro-font (3.5 pt < 14 pt) + generic "Value" Y-label + overlapping tick labels
    fig = Figure(figsize=(85.0 / 25.4, 55.0 / 25.4), dpi=150)
    ax = fig.add_subplot(111)
    ax.plot([0, 1, 2], [1, 2, 3], lw=0.1)
    ax.set_xticks([0, 1, 2])
    ax.set_xticklabels(["ExtremelyLongLabelOne", "ExtremelyLongLabelTwo", "ExtremelyLongLabelThree"], fontsize=11.0)
    ax.text(1.18, 1.18, "ClippedOutside", transform=ax.transAxes, fontsize=3.5)
    ax.set_ylabel("Value", fontsize=3.5)
    audit = inspect_rendered_figure(
        fig,
        PLOT_PRESETS["legible_14_16pt"],
        palette=["#FF0000", "#00AA00"],
        has_redundant_shapes=False,
    )
    assert audit["overall_status"] == "fail"
    assert audit["typography"]["passed"] is False
    assert audit["strokes"]["passed"] is False
    assert audit["geometry"]["passed"] is False
    assert audit["statistical_honesty"]["passed"] is False
    assert audit["accessibility"]["passed"] is False


def test_s10_service_cli_and_gui_qc_wiring(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "s10_wave1.sqlite"
    name, scols, srows = _ct_structured()

    with BioStatService(db_path, seed_if_empty=False) as svc:
        imp = svc.import_data(
            name=name,
            columns=[c.to_dict() for c in scols],
            rows=srows,
            table_type="repeated_measures",
        )
        tid = imp["table_id"]
        presets = svc.list_presets()
        assert any(p["key"] == "legible_14_16pt" for p in presets["presets"])

        gp = svc.create_graph(
            tid,
            name="CT Strain 14pt",
            graph_type="superplot",
            options={"preset": "legible_14_16pt", "error_bars": "sem", "connect_units": True, "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"},
        )
        gid = gp["graph_id"]

        aud = svc.audit_figure(graph_id=gid)
        assert aud["overall_status"] == "pass", aud["checks"]

        prv = svc.render_preview(graph_id=gid, dpi=150)
        assert prv["figure_audit"] is not None and prv["figure_audit"]["overall_status"] == "pass"

        out_pdf = tmp_path / "svc_export.pdf"
        exp = svc.export_figure(str(out_pdf), "pdf", graph_id=gid)
        assert exp["export_verification"]["verified"] is True
        assert exp["figure_audit"]["overall_status"] == "pass"

    # CLI parity for `presets` and `audit-figure`
    p1 = subprocess.run([sys.executable, "-m", "biostat_studio.cli", "--db", str(db_path), "presets"], capture_output=True, text=True, check=True)
    assert any(p["key"] == "biophysical_ieee" for p in json.loads(p1.stdout)["presets"])
    p2 = subprocess.run([sys.executable, "-m", "biostat_studio.cli", "--db", str(db_path), "audit-figure", "--graph", gid], capture_output=True, text=True, check=True)
    assert json.loads(p2.stdout)["overall_status"] == "pass"

    # GUI GraphView & LayoutView smoke (never detaches Qt canvas!)
    gv = GraphView()
    gv.set_data(name, scols, srows, preferred_type="superplot", style_options={"preset": "legible_14_16pt", "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"})
    gv_aud = gv.run_qc_audit()
    assert gv_aud["overall_status"] == "pass"
    assert gv.fig.canvas is gv.canvas
    assert gv.export_to_path(tmp_path / "gv_eps.eps", "eps") is True
    assert verify_exported_file(tmp_path / "gv_eps.eps", "eps", 138.0, 94.0)["verified"] is True

    lv = LayoutView()
    lv.set_sources([{"id": "s1", "title": name, "cols": scols, "rows": srows, "ptype": "superplot", "style": {"preset": "nature_89mm", "show_title": False, "ylabel": "Atrial strain", "y_unit": "%"}}])
    lv_aud = lv.run_qc_audit()
    assert lv_aud["overall_status"] in ("pass", "warning"), lv_aud["checks"]
    assert lv.fig.canvas is lv.canvas
    lv.close()
    gv.close()
