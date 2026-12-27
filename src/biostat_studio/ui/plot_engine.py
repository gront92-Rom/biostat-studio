"""Backend-agnostic publication-quality plot engine for BioStat Studio.

Contains NO Qt imports and never calls `matplotlib.use(...)` so it can be used
safely by GraphView, LayoutView, headless exports, and pytest.

Scientific & visual guarantees:
- Colorblind- (Okabe-Ito) and grayscale-safe palette with redundant shapes & linestyles.
- True typographic presets (`standard`, `compact_85mm`, `wide_175mm`), not naive downscaling.
- Honest `PlotReport` export validation (`ready` | `warning` | `blocked`).
- Zero silent curve fitting, zero silent p-value computation, zero silent `aggfunc="first"`.
- Preview-only grayscale / deuteranopia proofing (stripped on publication export).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import matplotlib as mpl
import matplotlib.patheffects as patheffects
import numpy as np
import pandas as pd
from matplotlib.colors import to_rgba
from matplotlib.lines import Line2D
from matplotlib.ticker import AutoMinorLocator, LogLocator, MaxNLocator, MultipleLocator
from matplotlib.transforms import Bbox
from scipy import stats

from biostat_studio.core.dual_view import detect_pseudoreplication
from biostat_studio.core.models import AnalysisResult, ColumnMeta, ColumnRole, TableType

# Okabe-Ito ordered for strong contrast in color, grayscale, and deuteranopia
DEFAULT_PALETTE: list[str] = [
    "#0072B2",  # blue
    "#D55E00",  # vermillion
    "#009E73",  # bluish green
    "#CC79A7",  # reddish purple
    "#E69F00",  # orange
    "#332288",  # indigo
    "#56B4E9",  # sky blue
    "#444444",  # dark charcoal
]

MARKER_CYCLE: list[str] = ["o", "s", "^", "D", "v", "P", "X", "h"]
# Reserve diamond ("D") exclusively for biological-unit means in SuperPlot
OBS_MARKER_CYCLE: list[str] = ["o", "s", "^", "v", "P", "X", "h", "*"]
LINESTYLE_CYCLE: list[str] = ["-", "--", "-.", ":"]

PLOT_TYPE_ITEMS: list[tuple[str, str]] = [
    ("XY / Dose–response (Scatter)", "xy"),
    ("XY Line + Points (Traces)", "xy_line"),
    ("Grouped scatter (Mean ± Error)", "grouped_scatter"),
    ("Bar + Individual points", "bar_points"),
    ("Distribution (Box + Points)", "distribution"),
    ("Paired / Before–After (Lines)", "paired"),
    ("SuperPlot (Animal/Donor nested)", "superplot"),
]

# S10.6 Cardiac Physiology Toolkit (kept separate from PLOT_TYPE_ITEMS for v0.4 7-core-type compat)
CARDIAC_PLOT_TYPE_ITEMS: list[tuple[str, str]] = [
    ("Cardiac: Kinetic trace (Mean±SEM / L-scale)", "kinetic_trace"),
    ("Cardiac: Normalized Spark / Event rate (Offset)", "spark_rate"),
    ("Cardiac: Bland–Altman agreement (Bias±1.96 SD)", "bland_altman"),
    ("Cardiac: Poincaré variability (SD1 / SD2)", "poincare"),
    ("Cardiac: Restitution / Frequency curve", "restitution"),
]
CARDIAC_PLOT_TYPE_KEYS: frozenset[str] = frozenset(k for _lbl, k in CARDIAC_PLOT_TYPE_ITEMS)
ALL_PLOT_TYPE_ITEMS: list[tuple[str, str]] = PLOT_TYPE_ITEMS + CARDIAC_PLOT_TYPE_ITEMS

INK_DARK = "#111827"
INK_MUTED = "#475569"
GRID_COLOR = "#e2e8f0"
MM: float = 1.0 / 25.4  # inches per millimeter

# Exact journal print rcParams (Arial + custom Arial mathtext, TrueType PDF, editable SVG)
JOURNAL_RC: dict[str, Any] = {
    "font.family": "sans-serif",
    "font.sans-serif": ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans"],
    "mathtext.fontset": "custom",
    "mathtext.rm": "Arial",
    "mathtext.it": "Arial:italic",
    "mathtext.bf": "Arial:bold",
    "axes.unicode_minus": False,
    "xtick.direction": "out",
    "ytick.direction": "out",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "legend.frameon": False,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "svg.fonttype": "none",
}
mpl.rcParams.update(JOURNAL_RC)

# Okabe-Ito ordering matching the 90x62 mm journal SuperPlot reference
JOURNAL_SUPERPLOT_PALETTE: list[str] = [
    "#009E73",  # bluish green
    "#0072B2",  # blue
    "#E69F00",  # orange
    "#D55E00",  # vermillion
    "#CC79A7",  # reddish purple
    "#332288",  # indigo
    "#56B4E9",  # sky blue
    "#444444",  # dark charcoal
]


@dataclass(frozen=True)
class PlotPreset:
    key: str
    label: str
    width_mm: float
    height_mm: float
    title_pt: float
    label_pt: float
    tick_pt: float
    legend_pt: float
    annot_pt: float
    spine_lw: float
    tick_lw: float
    data_lw: float
    err_lw: float
    mean_lw: float
    median_lw: float
    pair_lw: float
    fit_lw: float
    max_ticks: int
    min_ticks: int
    target_trace_markers: int
    mean_half_width: float
    capsize: float
    marker_size: float
    default_grid: bool
    screen_dpi: int
    # S10.1 Scientific Style Engine extensions (all optional for backward compat)
    tick_dir: str = "out"
    tick_len: float = 0.0        # 0 -> auto by preset key
    box_spines: bool = False     # True -> 4-sided frame (Biophysical / IEEE)
    minor_ticks: bool = False    # True -> minor ticks on numeric axes
    bw_linestyles: bool = False  # True -> B/W-safe linestyle + marker cycling
    panel_letter_pt: float = 8.0
    panel_letter_case: str = "upper"   # "upper" (A–D) | "lower" (a–d, Nature)
    panel_letter_weight: str = "bold"
    min_font_pt: float = 5.5
    min_line_pt: float = 0.25
    export_dpi: int = 600
    text_halo: bool = False      # True -> white Stroke halo on overlaid labels
    style_tier: str = "journal"  # "journal" | "grant" | "physics" | "large_text" | "presentation" | "legacy"


PLOT_PRESETS: dict[str, PlotPreset] = {
    "journal_90mm": PlotPreset(
        key="journal_90mm",
        label="Journal 90 × 62 mm",
        width_mm=90.0,
        height_mm=62.0,
        title_pt=9.2,
        label_pt=8.5,
        tick_pt=8.0,
        legend_pt=7.5,
        annot_pt=7.5,
        spine_lw=0.95,
        tick_lw=0.95,
        data_lw=1.60,
        err_lw=1.25,
        mean_lw=1.70,
        median_lw=1.75,
        pair_lw=1.20,
        fit_lw=1.65,
        max_ticks=6,
        min_ticks=4,
        target_trace_markers=8,
        mean_half_width=0.085,
        capsize=2.7,
        marker_size=48.0,
        default_grid=False,
        screen_dpi=150,
        tick_len=2.8,
        panel_letter_pt=9.5,
        min_font_pt=6.5,
        min_line_pt=0.60,
    ),
    "journal_compact": PlotPreset(
        key="journal_compact",
        label="Grant / Compact 72 × 50 mm (R01/AHA)",
        width_mm=72.0,
        height_mm=50.0,
        title_pt=8.8,
        label_pt=8.0,
        tick_pt=7.5,
        legend_pt=7.2,
        annot_pt=7.2,
        spine_lw=0.85,
        tick_lw=0.85,
        data_lw=1.45,
        err_lw=1.10,
        mean_lw=1.55,
        median_lw=1.60,
        pair_lw=1.10,
        fit_lw=1.50,
        max_ticks=6,
        min_ticks=4,
        target_trace_markers=7,
        mean_half_width=0.08,
        capsize=2.4,
        marker_size=38.0,
        default_grid=False,
        screen_dpi=165,
        tick_len=2.5,
        panel_letter_pt=8.8,
        min_font_pt=6.5,
        min_line_pt=0.55,
        style_tier="grant",
    ),
    "nature_89mm": PlotPreset(
        key="nature_89mm",
        label="Nature / NCB 1-col (89 × 62 mm, a–d)",
        width_mm=89.0,
        height_mm=62.0,
        title_pt=8.5,
        label_pt=8.0,
        tick_pt=7.4,
        legend_pt=7.0,
        annot_pt=7.0,
        spine_lw=0.80,
        tick_lw=0.80,
        data_lw=1.40,
        err_lw=1.10,
        mean_lw=1.50,
        median_lw=1.55,
        pair_lw=1.05,
        fit_lw=1.45,
        max_ticks=6,
        min_ticks=4,
        target_trace_markers=8,
        mean_half_width=0.085,
        capsize=2.5,
        marker_size=42.0,
        default_grid=False,
        screen_dpi=150,
        tick_dir="out",
        tick_len=2.6,
        panel_letter_pt=9.0,
        panel_letter_case="lower",
        panel_letter_weight="bold",
        min_font_pt=6.5,
        min_line_pt=0.60,
        export_dpi=450,
        style_tier="journal",
    ),
    "biophysical_ieee": PlotPreset(
        key="biophysical_ieee",
        label="Biophysical / IEEE (88 × 66 mm, 4-spine)",
        width_mm=88.0,
        height_mm=66.0,
        title_pt=9.0,
        label_pt=8.5,
        tick_pt=7.8,
        legend_pt=7.4,
        annot_pt=7.4,
        spine_lw=0.85,
        tick_lw=0.80,
        data_lw=1.50,
        err_lw=1.15,
        mean_lw=1.60,
        median_lw=1.65,
        pair_lw=1.15,
        fit_lw=1.55,
        max_ticks=6,
        min_ticks=4,
        target_trace_markers=9,
        mean_half_width=0.085,
        capsize=2.6,
        marker_size=40.0,
        default_grid=False,
        screen_dpi=150,
        tick_dir="in",
        tick_len=3.2,
        box_spines=True,
        minor_ticks=True,
        bw_linestyles=True,
        panel_letter_pt=9.5,
        panel_letter_case="upper",
        min_font_pt=7.0,
        min_line_pt=0.65,
        export_dpi=600,
        style_tier="physics",
    ),
    "legible_14_16pt": PlotPreset(
        key="legible_14_16pt",
        label="Large Text 14–16 pt (min 14 pt, clean)",
        width_mm=138.0,
        height_mm=94.0,
        title_pt=16.5,
        label_pt=16.0,
        tick_pt=15.0,
        legend_pt=14.5,
        annot_pt=14.5,
        spine_lw=1.75,
        tick_lw=1.75,
        data_lw=2.75,
        err_lw=2.10,
        mean_lw=2.90,
        median_lw=2.90,
        pair_lw=2.15,
        fit_lw=2.75,
        max_ticks=5,
        min_ticks=3,
        target_trace_markers=8,
        mean_half_width=0.095,
        capsize=4.5,
        marker_size=125.0,
        default_grid=False,
        screen_dpi=115,
        tick_dir="out",
        tick_len=4.8,
        panel_letter_pt=18.0,
        panel_letter_case="upper",
        min_font_pt=14.0,
        min_line_pt=1.35,
        export_dpi=300,
        text_halo=True,
        style_tier="large_text",
    ),
    "slide_16x9": PlotPreset(
        key="slide_16x9",
        label="Presentation / Poster 16:9 (16–20 pt)",
        width_mm=192.0,
        height_mm=108.0,
        title_pt=21.0,
        label_pt=19.5,
        tick_pt=17.5,
        legend_pt=16.5,
        annot_pt=16.5,
        spine_lw=2.10,
        tick_lw=2.10,
        data_lw=3.30,
        err_lw=2.50,
        mean_lw=3.50,
        median_lw=3.50,
        pair_lw=2.60,
        fit_lw=3.30,
        max_ticks=5,
        min_ticks=3,
        target_trace_markers=9,
        mean_half_width=0.10,
        capsize=5.4,
        marker_size=175.0,
        default_grid=False,
        screen_dpi=96,
        tick_dir="out",
        tick_len=5.5,
        panel_letter_pt=24.0,
        panel_letter_case="upper",
        min_font_pt=16.0,
        min_line_pt=1.65,
        export_dpi=300,
        text_halo=True,
        style_tier="presentation",
    ),
    "journal_120mm": PlotPreset(
        key="journal_120mm",
        label="Journal 120 × 78 mm (1.5-col)",
        width_mm=120.0,
        height_mm=78.0,
        title_pt=9.5,
        label_pt=8.8,
        tick_pt=8.2,
        legend_pt=7.8,
        annot_pt=7.8,
        spine_lw=0.90,
        tick_lw=0.90,
        data_lw=1.55,
        err_lw=1.20,
        mean_lw=1.65,
        median_lw=1.70,
        pair_lw=1.15,
        fit_lw=1.60,
        max_ticks=6,
        min_ticks=4,
        target_trace_markers=10,
        mean_half_width=0.11,
        capsize=2.8,
        marker_size=52.0,
        default_grid=False,
        screen_dpi=135,
        min_font_pt=7.0,
        min_line_pt=0.65,
    ),
    "standard": PlotPreset(
        key="standard",
        label="Standard (150×100 mm)",
        width_mm=150.0,
        height_mm=100.0,
        title_pt=10.0,
        label_pt=9.0,
        tick_pt=8.5,
        legend_pt=8.0,
        annot_pt=7.8,
        spine_lw=0.95,
        tick_lw=0.90,
        data_lw=1.50,
        err_lw=1.15,
        mean_lw=1.90,
        median_lw=2.00,
        pair_lw=0.95,
        fit_lw=1.80,
        max_ticks=5,
        min_ticks=3,
        target_trace_markers=12,
        mean_half_width=0.15,
        capsize=3.8,
        marker_size=38.0,
        default_grid=True,
        screen_dpi=110,
    ),
    "compact_85mm": PlotPreset(
        key="compact_85mm",
        label="Compact 85 mm (single-col)",
        width_mm=85.0,
        height_mm=64.0,
        title_pt=8.8,
        label_pt=8.0,
        tick_pt=7.2,
        legend_pt=7.0,
        annot_pt=7.0,
        spine_lw=0.85,
        tick_lw=0.80,
        data_lw=1.25,
        err_lw=0.95,
        mean_lw=1.60,
        median_lw=1.70,
        pair_lw=0.85,
        fit_lw=1.45,
        max_ticks=4,
        min_ticks=3,
        target_trace_markers=8,
        mean_half_width=0.13,
        capsize=2.8,
        marker_size=24.0,
        default_grid=False,
        screen_dpi=145,
    ),
    "wide_175mm": PlotPreset(
        key="wide_175mm",
        label="Double-col 175 mm",
        width_mm=175.0,
        height_mm=88.0,
        title_pt=9.5,
        label_pt=8.8,
        tick_pt=8.0,
        legend_pt=7.8,
        annot_pt=7.5,
        spine_lw=0.95,
        tick_lw=0.85,
        data_lw=1.45,
        err_lw=1.10,
        mean_lw=1.80,
        median_lw=1.90,
        pair_lw=0.90,
        fit_lw=1.70,
        max_ticks=5,
        min_ticks=3,
        target_trace_markers=14,
        mean_half_width=0.15,
        capsize=3.5,
        marker_size=34.0,
        default_grid=True,
        screen_dpi=108,
    ),
}

PRESET_ITEMS: list[tuple[str, str]] = [
    (p.label, p.key) for p in PLOT_PRESETS.values()
]

PROOFING_ITEMS: list[tuple[str, str]] = [
    ("Color (publication)", "none"),
    ("Grayscale proof", "grayscale"),
    ("Deuteranopia proof", "deuteranopia"),
]

BRACKET_FORMAT_ITEMS: list[tuple[str, str]] = [
    ("Stars + p (** p=0.004)", "stars_p"),
    ("Stars (* / ** / ***)", "stars"),
    ("Exact p (p = 0.012)", "p_value"),
    ("Compact p (p=0.012)", "compact_p"),
]

BRACKET_STYLE_ITEMS: list[tuple[str, str]] = [
    ("Bracket (┌──┐)", "bracket"),
    ("Flat bar (───)", "line"),
]


@dataclass
class PlotReport:
    status: str = "ready"  # "ready" | "warning" | "blocked"
    blocking_issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_exportable(self) -> bool:
        return self.status != "blocked" and not self.blocking_issues

    def block(self, msg: str) -> None:
        if msg not in self.blocking_issues:
            self.blocking_issues.append(msg)
        self.status = "blocked"

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)
        if self.status == "ready":
            self.status = "warning"


# ── Pure color & proofing utilities ──────────────────────────────────────────

def hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    s = hex_color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return (0.0, 0.0, 0.0)
    return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)


def rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    r, g, b = (max(0, min(255, int(round(c * 255.0)))) for c in rgb)
    return f"#{r:02X}{g:02X}{b:02X}"


def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1.0 / 2.4)) - 0.055


def color_luminance(hex_color: str) -> float:
    r, g, b = hex_to_rgb(hex_color)
    return 0.2126 * _srgb_to_linear(r) + 0.7152 * _srgb_to_linear(g) + 0.0722 * _srgb_to_linear(b)


def contrast_ratio_hex(fg_hex: str, bg_hex: str = "#FFFFFF") -> float:
    l1, l2 = sorted((color_luminance(fg_hex), color_luminance(bg_hex)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def simulate_grayscale_hex(hex_color: str) -> str:
    lum = color_luminance(hex_color)
    v = _linear_to_srgb(lum)
    return rgb_to_hex((v, v, v))


def simulate_deuteranopia_hex(hex_color: str) -> str:
    """Viénot, Brettel & Mollon (1999) sRGB-space deuteranopia simulation."""
    r, g, b = hex_to_rgb(hex_color)
    rl, gl, bl = _srgb_to_linear(r), _srgb_to_linear(g), _srgb_to_linear(b)
    dr = 0.29275 * rl + 0.70725 * gl + 0.0 * bl
    dg = 0.29275 * rl + 0.70725 * gl + 0.0 * bl
    db = -0.02234 * rl + 0.02234 * gl + 1.0 * bl
    return rgb_to_hex((_linear_to_srgb(dr), _linear_to_srgb(dg), _linear_to_srgb(db)))


def apply_proofing_color(hex_color: str, mode: str) -> str:
    m = (mode or "none").strip().lower()
    if m == "grayscale":
        return simulate_grayscale_hex(hex_color)
    if m == "deuteranopia":
        return simulate_deuteranopia_hex(hex_color)
    return hex_color


# ── Type inference & verified result extraction ──────────────────────────────

def infer_default_plot_type(
    table_type: TableType | None,
    scols: list[ColumnMeta],
    srows: list[list[Any]],
    linked_result: AnalysisResult | None = None,
) -> str:
    """Pick a sensible initial plot type matching table structure and linked analysis."""
    if linked_result is not None and linked_result.method_id == "count_glmm":
        return "spark_rate"
    if (
        linked_result is None
        and any(c.role == ColumnRole.OFFSET for c in scols)
        and any(c.role == ColumnRole.VALUE for c in scols)
    ):
        return "spark_rate"
    if linked_result is not None and linked_result.method_id in (
        "nonlinear_regression",
        "dose_response",
        "correlation",
    ):
        return "xy"
    if table_type == TableType.XY:
        if (
            linked_result is None
            and any(c.role in (ColumnRole.SUBUNIT, ColumnRole.SUBJECT) for c in scols)
            and len(srows) >= 24
        ):
            x_col = next((c for c in scols if c.role == ColumnRole.TIME_OR_DOSE), None)
            x_low = (x_col.name.lower() if x_col else "")
            if any(tok in x_low for tok in ("di_", "bcl", "hz", "freq")):
                return "restitution"
            if any(tok in x_low for tok in ("time", "_ms", "_s")):
                return "kinetic_trace"
        return "xy"
    if detect_pseudoreplication(scols, srows).is_detected:
        return "superplot"
    if linked_result is not None and linked_result.method_id in (
        "ttest_paired",
        "wilcoxon_signed_rank",
    ):
        return "paired"
    return "grouped_scatter"


def _clean_title_for_y_label(title: str) -> str:
    """Strip wrapper prefixes and '(demo)' tags so wide tables get a clean Y-axis label."""
    s = str(title or "").strip()
    for pfx in ("Fig — ", "Fig: ", "Figure — ", "Table: "):
        if s.startswith(pfx):
            s = s[len(pfx) :].strip()
    s = re.sub(r"\s*\(demo\)\s*$", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\s+demo\s*$", "", s, flags=re.IGNORECASE).strip()
    if s.lower() in {"", "figure", "data table", "imported table", "table", "untitled", "123"}:
        return ""
    return s


def build_default_graph_options(
    table_name: str,
    table_type: TableType | None,
    scols: list[ColumnMeta],
    srows: list[list[Any]],
    ptype: str,
    *,
    linked_result: AnalysisResult | None = None,
    available_results: list[AnalysisResult] | None = None,
) -> dict[str, Any]:
    """Return complete publication-ready default GraphSpec options for zero-tweak creation."""
    grp_cols = [c.name for c in scols if c.role in (ColumnRole.GROUP, ColumnRole.FACTOR)]
    col_idx = {c.name: i for i, c in enumerate(scols)}
    n_groups = 0
    if grp_cols and grp_cols[0] in col_idx and srows:
        gi = col_idx[grp_cols[0]]
        n_groups = len({str(r[gi]) for r in srows if gi < len(r) and r[gi] is not None and str(r[gi]).strip() != ""})

    preset_key = "journal_120mm" if (n_groups >= 5 or ptype == "kinetic_trace") else "journal_90mm"
    opts: dict[str, Any] = {
        "preset": preset_key,
        "show_title": False,
        "error_bars": "sem",
        "connect_units": True,
        "superplot_obs_layout": "beeswarm",
        "bracket_format": "stars",
    }

    # Auto-detect log X axis on wide-range strictly positive dose/concentration XY data
    if ptype == "xy" and srows:
        x_meta = next((c for c in scols if c.role == ColumnRole.TIME_OR_DOSE), None)
        if x_meta is not None and x_meta.name in col_idx:
            xi = col_idx[x_meta.name]
            xs: list[float] = []
            for r in srows:
                if xi < len(r) and r[xi] is not None:
                    try:
                        fv = float(r[xi])
                        if math.isfinite(fv):
                            xs.append(fv)
                    except (TypeError, ValueError):
                        pass
            if xs and min(xs) > 0 and (max(xs) / min(xs)) >= 50.0:
                x_low = x_meta.name.lower()
                is_dose_like = any(tok in x_low for tok in ("dose", "conc", "agonist", "drug", "ec50", "ic50"))
                linked_dr = (
                    linked_result is not None
                    and linked_result.status == "ok"
                    and not linked_result.is_stale
                    and linked_result.method_id == "dose_response"
                    and not bool((linked_result.metrics or {}).get("x_is_log10", False))
                )
                if linked_dr or is_dose_like:
                    opts["log_x"] = True

    # Auto-attach verified fit mode when linked to a current regression / dose-response run
    if linked_result is not None and linked_result.status == "ok" and not linked_result.is_stale:
        if linked_result.method_id == "dose_response":
            opts["fit_mode"] = "ll4"
        elif linked_result.method_id == "nonlinear_regression":
            mname = str((linked_result.metrics or {}).get("model", "")).lower()
            if "exp" in mname:
                opts["fit_mode"] = "exp_decay"
            elif "linear" in mname:
                opts["fit_mode"] = "linear"
            else:
                opts["fit_mode"] = "ll4"

    # Auto-enable verified comparison brackets when a current hypothesis test exists
    res_pool: list[AnalysisResult | None] = []
    if linked_result is not None:
        res_pool.append(linked_result)
    if available_results:
        res_pool.extend(available_results)
    if res_pool and extract_stat_brackets_from_results(res_pool):
        opts["show_brackets"] = True

    return opts


def extract_verified_fit(result: AnalysisResult | None) -> dict[str, Any] | None:
    """Extract fitted curve parameters ONLY from a current, non-stale, ok AnalysisResult."""
    if result is None or result.status != "ok" or result.is_stale:
        return None
    if result.method_id not in ("nonlinear_regression", "dose_response"):
        return None
    m = result.metrics or {}
    conf = float(m.get("confidence_level", 0.95) or 0.95)
    n_pts = m.get("n_points")
    for tbl in result.summary_tables:
        t_low = str(tbl.get("title", "")).lower()
        if "parameter" in t_low or "drc" in t_low or "lm (linear)" in t_low or "nls (" in t_low:
            params: dict[str, float] = {}
            param_details: dict[str, dict[str, float | None]] = {}
            for r in tbl.get("rows", []):
                raw_val = r.get("estimate") if r.get("estimate") is not None else r.get("Estimate")
                if raw_val is None:
                    continue
                pname = str(r.get("param", ""))
                try:
                    est = float(raw_val)
                except (TypeError, ValueError):
                    continue
                params[pname] = est

                def _opt_f(keys: tuple[str, ...]) -> float | None:
                    for k in keys:
                        if k in r and r[k] is not None:
                            try:
                                v = float(r[k])
                                return v if math.isfinite(v) else None
                            except (TypeError, ValueError):
                                return None
                    return None

                se_val = _opt_f(("se", "Std. Error", "stderr"))
                ci_lo = _opt_f(("ci_low", "lower"))
                ci_hi = _opt_f(("ci_high", "upper"))
                if (ci_lo is None or ci_hi is None) and se_val is not None:
                    n_p = len(tbl.get("rows", []))
                    dof = max(int(n_pts) - n_p, 1) if n_pts else 10
                    t_c = float(stats.t.ppf(0.5 + conf / 2.0, dof))
                    ci_lo = est - t_c * se_val
                    ci_hi = est + t_c * se_val
                param_details[pname] = {
                    "estimate": est,
                    "se": se_val,
                    "ci_low": ci_lo,
                    "ci_high": ci_hi,
                }
            if params:
                norm: dict[str, float] = dict(params)
                norm_details: dict[str, dict[str, float | None]] = dict(param_details)
                for src_k, dst_k in (("y0", "Y0"), ("plateau", "Plateau"), ("k", "K")):
                    if src_k in norm and dst_k not in norm:
                        norm[dst_k] = norm[src_k]
                        norm_details[dst_k] = dict(norm_details[src_k])
                if all(k in norm for k in ("b:(Intercept)", "c:(Intercept)", "d:(Intercept)", "e:(Intercept)")):
                    norm["hill_slope"] = -norm["b:(Intercept)"]
                    norm["bottom"] = norm["c:(Intercept)"]
                    norm["top"] = norm["d:(Intercept)"]
                    b_det = norm_details.get("b:(Intercept)", {})
                    c_det = norm_details.get("c:(Intercept)", {})
                    d_det = norm_details.get("d:(Intercept)", {})
                    e_det = norm_details.get("e:(Intercept)", {})
                    norm_details["hill_slope"] = {
                        "estimate": -norm["b:(Intercept)"],
                        "se": b_det.get("se"),
                        "ci_low": (-b_det["ci_high"]) if b_det.get("ci_high") is not None else None,
                        "ci_high": (-b_det["ci_low"]) if b_det.get("ci_low") is not None else None,
                    }
                    norm_details["bottom"] = dict(c_det)
                    norm_details["top"] = dict(d_det)
                    e_val = norm["e:(Intercept)"]
                    if e_val > 0:
                        log_e = float(np.log10(e_val))
                        norm["log10_EC50"] = log_e
                        e_lo = e_det.get("ci_low")
                        e_hi = e_det.get("ci_high")
                        norm_details["log10_EC50"] = {
                            "estimate": log_e,
                            "se": None,
                            "ci_low": float(np.log10(e_lo)) if (e_lo is not None and e_lo > 0) else None,
                            "ci_high": float(np.log10(e_hi)) if (e_hi is not None and e_hi > 0) else None,
                        }
                return {
                    "run_id": result.run_id,
                    "method_id": result.method_id,
                    "model": str(m.get("model", "")),
                    "params": norm,
                    "param_details": norm_details,
                    "r_squared": m.get("r_squared"),
                    "x_min": m.get("x_min"),
                    "x_max": m.get("x_max"),
                    "n_points": n_pts,
                    "x_is_log10": bool(m.get("x_is_log10", False)),
                    "confidence_level": conf,
                    "metrics": dict(m),
                    "fit_curve": m.get("fit_curve"),
                }
    return None


def _strip_outer_parens(s: str) -> str:
    txt = s.strip()
    while len(txt) >= 2 and txt.startswith("(") and txt.endswith(")"):
        depth = 0
        balanced = True
        for i, ch in enumerate(txt):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(txt) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            txt = txt[1:-1].strip()
        else:
            break
    return txt


def _parse_contrast_pair(text: str) -> tuple[str, str] | None:
    """Parse 'A vs B' or 'A - B' (stripping R emmeans outer parens like '(Exendin-4)')."""
    raw = str(text or "").strip()
    if not raw:
        return None
    if " vs " in raw:
        a, b = raw.split(" vs ", 1)
        g1, g2 = _strip_outer_parens(a), _strip_outer_parens(b)
        return (g1, g2) if g1 and g2 and g1 != g2 else None
    if " - " in raw:
        # Split on ' - ' only at parenthesis depth 0 so hyphenated names inside parens stay intact
        depth = 0
        for i in range(len(raw) - 2):
            ch = raw[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and raw[i : i + 3] == " - ":
                g1 = _strip_outer_parens(raw[:i])
                g2 = _strip_outer_parens(raw[i + 3 :])
                return (g1, g2) if g1 and g2 and g1 != g2 else None
    return None


def _safe_p_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return None
    return fv if math.isfinite(fv) and 0.0 <= fv <= 1.0 else None


def extract_stat_brackets(result: AnalysisResult | None) -> list[dict[str, Any]]:
    """Extract pairwise p-values strictly from a current, non-stale, ok AnalysisResult."""
    if result is None or result.status != "ok" or result.is_stale:
        return []
    brackets: list[dict[str, Any]] = []
    meta_common = {
        "run_id": result.run_id,
        "analysis_id": result.analysis_id,
        "method_id": result.method_id,
        "source": "verified",
    }
    if result.method_id in ("ttest_independent", "ttest_paired", "mann_whitney", "wilcoxon_signed_rank"):
        pair = _parse_contrast_pair(str(result.metrics.get("comparison", "")))
        pval = _safe_p_float(result.metrics.get("p_value"))
        if pair and pval is not None:
            brackets.append({"g1": pair[0], "g2": pair[1], "p": pval, **meta_common})
    elif result.method_id in ("one_way_anova", "rm_anova", "mixed_effects", "kruskal_wallis"):
        for tbl in result.summary_tables:
            t_low = str(tbl.get("title", "")).lower()
            if not any(k in t_low for k in ("post-hoc", "emmeans", "dunn", "pairwise")):
                continue
            for r in tbl.get("rows", []):
                if "group1" in r and "group2" in r and "p-adj" in r:
                    pval = _safe_p_float(r.get("p-adj"))
                    if pval is not None:
                        brackets.append({"g1": str(r["group1"]).strip(), "g2": str(r["group2"]).strip(), "p": pval, **meta_common})
                elif "comparison" in r and ("p_adj" in r or "p-adj" in r or "p_value" in r):
                    pair = _parse_contrast_pair(str(r.get("comparison", "")))
                    pval = _safe_p_float(r.get("p_adj", r.get("p-adj", r.get("p_value"))))
                    if pair and pval is not None:
                        brackets.append({"g1": pair[0], "g2": pair[1], "p": pval, **meta_common})
                elif "contrast" in r and ("p.value" in r or "p_value" in r or "p_adj" in r):
                    pair = _parse_contrast_pair(str(r.get("contrast", "")))
                    pval = _safe_p_float(r.get("p.value", r.get("p_value", r.get("p_adj"))))
                    if pair and pval is not None:
                        brackets.append({"g1": pair[0], "g2": pair[1], "p": pval, **meta_common})
    return brackets


def extract_stat_brackets_from_results(results: list[AnalysisResult | None]) -> list[dict[str, Any]]:
    """Aggregate and deduplicate verified brackets across multiple current AnalysisResults."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for res in results:
        for br in extract_stat_brackets(res):
            key = (str(br.get("run_id", "")), br["g1"], br["g2"])
            if key not in seen:
                seen.add(key)
                out.append(br)
    return out


# ── Formatting & layout helpers ──────────────────────────────────────────────

def _p_stars(p: float) -> str:
    if p < 0.0001:
        return "****"
    if p < 0.001:
        return "***"
    if p < 0.01:
        return "**"
    if p < 0.05:
        return "*"
    return "ns"


def format_stat_label(p: float | None = None, label: str = "", fmt: str = "stars_p") -> str:
    """Format a comparison bracket label cleanly according to `fmt`."""
    custom = str(label or "").strip()
    if custom:
        return custom
    if p is None or not math.isfinite(p):
        return ""
    st = _p_stars(p)
    if fmt == "stars":
        return st
    if fmt == "p_value":
        if p < 0.0001:
            return "p < 0.0001"
        if p < 0.001:
            return f"p = {p:.1e}"
        return f"p = {p:.3f}"
    if fmt == "compact_p":
        if p < 0.0001:
            return "p<0.0001"
        if p < 0.001:
            return f"p={p:.1e}"
        return f"p={p:.3f}"
    # default: stars_p
    if p < 0.0001:
        return "**** (p<0.0001)"
    if p < 0.001:
        return f"*** (p={p:.1e})"
    if p < 0.01:
        return f"** (p={p:.3f})"
    if p < 0.05:
        return f"* (p={p:.3f})"
    return f"ns (p={p:.3f})"


def _p_label(p: float) -> str:
    return format_stat_label(p=p, fmt="stars_p")


def _fmt_num(val: float | None, sig: int = 3) -> str:
    if val is None or not math.isfinite(val):
        return "NA"
    if val == 0:
        return "0"
    av = abs(val)
    if av >= 1000 or av < 0.001:
        return f"{val:.{max(sig - 1, 1)}e}"
    return f"{val:.{sig}g}"


def _sanitize_arial_superscripts(text: str) -> str:
    """Convert Unicode superscripts missing from Windows Arial to mathtext on all presets."""
    if not text or "$" in text:
        return text
    out = text
    for old, new in (("²⁺", "$^{2+}$"), ("⁺", "$^+$"), ("⁻", "$^-$")):
        if old in out:
            out = out.replace(old, new)
    return out


def _sanitize_arial_text(text: str) -> str:
    """Convert Unicode superscripts/subscripts missing from Windows Arial to mathtext."""
    if not text or "$" in text:
        return text
    repl = (
        ("²⁺", "$^{2+}$"),
        ("⁺", "$^+$"),
        ("⁻", "$^-$"),
        ("₀", "$_0$"),
        ("₁", "$_1$"),
        ("₂", "$_2$"),
    )
    out = text
    for old, new in repl:
        if old in out:
            out = out.replace(old, new)
    return out


_UNIT_SUFFIX_MAP: tuple[tuple[str, str], ...] = (
    ("_percent", "%"),
    ("_sec", "s"),
    ("_min", "min"),
    ("_pct", "%"),
    ("_ms", "ms"),
    ("_hr", "h"),
    ("_hz", "Hz"),
    ("_nm", "nM"),
    ("_um", "µm"),
    ("_mm", "mm"),
    ("_mv", "mV"),
    ("_pa", "pA"),
    ("_pm", "pM"),
    ("_s", "s"),
    ("_h", "h"),
)
_UNIT_SUFFIX_CASE_MAP: tuple[tuple[str, str], ...] = (
    ("_uM", "µM"),
    ("_mM", "mM"),
    ("_nM", "nM"),
    ("_pM", "pM"),
    ("_um", "µm"),
    ("_mm", "mm"),
    ("_Hz", "Hz"),
    ("_mV", "mV"),
    ("_pA", "pA"),
)


def infer_col_label_and_unit(col_name: str) -> tuple[str, str]:
    """Parse common scientific column suffixes (e.g. Dose_nM, Peak_dF_F0) into (label, unit)."""
    raw = col_name.strip()
    if not raw:
        return "", ""
    low = raw.lower()
    if low == "df_f0":
        return "Fluorescence", "ΔF/F₀"
    if low.endswith("_df_f0"):
        return raw[: -len("_df_f0")].replace("_", " ").strip(), "ΔF/F₀"
    if low == "dr_r0":
        return "FRET ratio", "ΔR/R₀"
    if low.endswith("_dr_r0"):
        return raw[: -len("_dr_r0")].replace("_", " ").strip(), "ΔR/R₀"
    for suf, unit in _UNIT_SUFFIX_CASE_MAP:
        if raw.endswith(suf) and len(raw) > len(suf):
            return raw[: -len(suf)].replace("_", " ").strip(), unit
    for suf, unit in _UNIT_SUFFIX_MAP:
        if low.endswith(suf) and len(raw) > len(suf):
            return raw[: -len(suf)].replace("_", " ").strip(), unit
    return raw.replace("_", " ").strip(), ""


def _format_axis_label(col_name: str, override: str, unit: str, ptype: str = "", *, sanitize_arial: bool = False) -> str:
    base = override.strip() if override.strip() else col_name.strip()
    u = unit.strip()
    if not override.strip():
        if base == "Dose_or_Time":
            base = "Time" if ptype in ("xy_line", "kinetic_trace") else "Dose / Time"
        elif u:
            if base.lower().endswith(f"_{u.lower()}"):
                base = base[: -(len(u) + 1)]
            base = base.replace("_", " ")
        else:
            parsed_base, parsed_unit = infer_col_label_and_unit(base)
            base = parsed_base
            if parsed_unit:
                u = parsed_unit
    text = f"{base} ({u})" if (u and base and f"({u})" not in base and f"[{u}]" not in base) else base
    return _sanitize_arial_text(text) if sanitize_arial else text


JOURNAL_PRESET_KEYS = frozenset({
    "journal_90mm",
    "journal_compact",
    "journal_120mm",
    "nature_89mm",
    "biophysical_ieee",
    "legible_14_16pt",
    "slide_16x9",
})

_PRESET_ALIASES: dict[str, str] = {
    "grant_compact": "journal_compact",
    "grant_72mm": "journal_compact",
    "nature": "nature_89mm",
    "ieee": "biophysical_ieee",
    "biophysical": "biophysical_ieee",
    "large_14_16pt": "legible_14_16pt",
    "large_text": "legible_14_16pt",
    "presentation": "slide_16x9",
    "poster": "slide_16x9",
}


def _resolve_preset(style: dict[str, Any]) -> PlotPreset:
    key = str(style.get("preset", "") or "").strip()
    key = _PRESET_ALIASES.get(key, key)
    if key in PLOT_PRESETS:
        return PLOT_PRESETS[key]
    if style.get("compact"):
        return PLOT_PRESETS["compact_85mm"]
    return PLOT_PRESETS["standard"]


def list_style_presets() -> list[dict[str, Any]]:
    """Return structured metadata for all S10.1 Scientific Style Engine presets."""
    out: list[dict[str, Any]] = []
    for p in PLOT_PRESETS.values():
        out.append({
            "key": p.key,
            "label": p.label,
            "style_tier": p.style_tier,
            "width_mm": p.width_mm,
            "height_mm": p.height_mm,
            "font_range_pt": [min(p.legend_pt, p.tick_pt, p.annot_pt), max(p.title_pt, p.label_pt)],
            "min_font_pt": p.min_font_pt,
            "spine_lw": p.spine_lw,
            "tick_dir": p.tick_dir,
            "box_spines": p.box_spines,
            "minor_ticks": p.minor_ticks,
            "panel_letter_case": p.panel_letter_case,
            "panel_letter_pt": p.panel_letter_pt,
            "export_dpi": p.export_dpi,
        })
    return out


def _resolve_x_col(
    df: pd.DataFrame,
    cols: list[ColumnMeta],
    ycol: str,
    x_override: str,
) -> str | None:
    """Resolve a strict numeric X column != ycol (never falls back to Row_ID)."""
    if x_override:
        if x_override in df.columns:
            return x_override
        return None
    for role in (ColumnRole.TIME_OR_DOSE, ColumnRole.COVARIATE):
        for c in cols:
            if c.role == role and c.name in df.columns and c.name != ycol:
                if pd.to_numeric(df[c.name], errors="coerce").notna().any():
                    return c.name
    for c in cols:
        if c.name == ycol or c.name == "Row_ID" or c.name not in df.columns:
            continue
        if c.role in (ColumnRole.GROUP, ColumnRole.FACTOR, ColumnRole.SUBJECT, ColumnRole.SUBUNIT, ColumnRole.LABEL):
            continue
        if pd.to_numeric(df[c.name], errors="coerce").notna().any():
            return c.name
    return None


def _draw_notice(ax: Any, text: str, preset: PlotPreset, is_error: bool = False) -> None:
    bg = "#fef2f2" if is_error else "#fff7e6"
    ec = "#dc2626" if is_error else "#d97706"
    fg = "#7f1d1d" if is_error else "#7a4b0b"
    ax.text(
        0.5,
        0.5,
        text,
        transform=ax.transAxes,
        fontsize=preset.annot_pt,
        color=fg,
        va="center",
        ha="center",
        wrap=True,
        bbox={"boxstyle": "round,pad=0.35", "facecolor": bg, "edgecolor": ec, "linewidth": max(0.75, preset.spine_lw), "alpha": 0.96},
        zorder=10,
    )


def _draw_top_badge(ax: Any, text: str, preset: PlotPreset, is_error: bool = False) -> None:
    bg = "#fef2f2" if is_error else "#fff7e6"
    ec = "#dc2626" if is_error else "#d97706"
    fg = "#7f1d1d" if is_error else "#7a4b0b"
    ax.text(
        0.02,
        0.96,
        text,
        transform=ax.transAxes,
        fontsize=preset.annot_pt,
        color=fg,
        va="top",
        ha="left",
        bbox={"boxstyle": "round,pad=0.28", "facecolor": bg, "edgecolor": ec, "linewidth": max(0.75, preset.spine_lw), "alpha": 0.96},
        zorder=10,
    )


def _compute_markevery(y: np.ndarray, target_markers: int) -> list[int]:
    """Return integer valid indices capped at `target_markers`, always keeping isolated points."""
    valid_idx = np.flatnonzero(np.isfinite(y))
    n = len(valid_idx)
    if n == 0:
        return []
    if n <= 15 or n <= target_markers:
        return [int(i) for i in valid_idx]

    chosen: set[int] = set()
    # Preserve isolated valid points surrounded by NaN or series boundaries
    for idx in valid_idx:
        left_nan = (idx == 0) or (not np.isfinite(y[idx - 1]))
        right_nan = (idx == len(y) - 1) or (not np.isfinite(y[idx + 1]))
        if left_nan and right_nan:
            chosen.add(int(idx))
    # Fill remaining budget evenly across valid indices (including endpoints)
    budget = max(2, target_markers - len(chosen))
    picks = np.linspace(0, n - 1, num=min(budget, n), dtype=int)
    for p in picks:
        chosen.add(int(valid_idx[p]))
    return sorted(chosen)


def _set_axis_label_with_note(
    ax: Any,
    label_text: str,
    notes: list[str],
    preset: PlotPreset,
) -> None:
    is_journal = preset.key in JOURNAL_PRESET_KEYS
    lpad = 2.0 if is_journal else 3.0
    clean_notes = [(_sanitize_arial_text(n.strip()) if is_journal else n.strip()) for n in notes if n and n.strip()]
    label_clean = _sanitize_arial_text(label_text) if is_journal else label_text
    if clean_notes:
        joined = " | ".join(clean_notes)
        full = f"{label_clean}\n{joined}" if label_clean else joined
        # When footnote is bundled into xlabel, use annot_pt (strictly 7.0-7.8 pt) so it fits 85mm cleanly
        ax.set_xlabel(full, fontsize=preset.annot_pt, color=INK_DARK, labelpad=2.5 if is_journal else 3.5)
    elif label_clean:
        ax.set_xlabel(label_clean, fontsize=preset.label_pt, color=INK_DARK, labelpad=lpad)
    else:
        ax.set_xlabel("")


def _pluralize_unit(unit_name: str, count: int) -> str:
    clean = unit_name.strip()
    if count == 1:
        return clean
    if clean.endswith("s"):
        return clean
    return f"{clean}s"


def _nice_journal_ylim(values: np.ndarray) -> tuple[float, float, np.ndarray] | None:
    """Compute round 1-2-5 Y limits and ticks with headroom (never 2.5 steps)."""
    fin = values[np.isfinite(values)]
    if len(fin) < 2:
        return None
    vmin = float(np.min(fin))
    vmax = float(np.max(fin))
    span = vmax - vmin
    if span <= 0 or not math.isfinite(span):
        return None
    lo_raw = vmin - 0.05 * span
    hi_raw = vmax + 0.06 * span
    if vmin >= 0 and lo_raw < 0:
        lo_raw = 0.0

    rough = max(hi_raw - lo_raw, 1e-12) / 5.0
    exp = math.floor(math.log10(rough))
    best: tuple[float, float, float, int] | None = None
    for e_off in (-1, 0, 1):
        scale = 10.0 ** (exp + e_off)
        for mult in (1.0, 2.0, 5.0):
            step = mult * scale
            lo_t = math.floor(lo_raw / step) * step
            hi_t = math.ceil(hi_raw / step) * step
            if vmin >= 0 and lo_t < 0:
                lo_t = 0.0
            n_int = int(round((hi_t - lo_t) / step))
            if 4 <= n_int <= 6:
                score = abs(n_int - 5) * 100.0 + (hi_t - lo_t) / span
                if best is None or score < best[0]:
                    best = (score, lo_t, hi_t, n_int)
    if best is None:
        scale = 10.0 ** exp
        step = scale * (5.0 if rough / scale > 2.5 else (2.0 if rough / scale > 1.2 else 1.0))
        lo_t = math.floor(lo_raw / step) * step
        hi_t = math.ceil(hi_raw / step) * step
        if vmin >= 0 and lo_t < 0:
            lo_t = 0.0
        n_int = max(1, int(round((hi_t - lo_t) / step)))
    else:
        _, lo_t, hi_t, n_int = best
        step = (hi_t - lo_t) / n_int
    ticks = np.array([lo_t + k * step for k in range(n_int + 1)], dtype=float)
    return lo_t, hi_t, ticks


def _expand_unit_legend_label(u: str, unit_col: str) -> str:
    """Expand compact IDs like 'P1' with unit_col='Patient' to 'Patient 1'."""
    m = re.match(r"^([A-Za-z])(\d+)$", u.strip())
    if m and unit_col and unit_col[0].lower() == m.group(1).lower():
        return f"{unit_col} {int(m.group(2))}"
    return u


def _apply_axis_chrome(
    ax: Any,
    preset: PlotPreset,
    *,
    is_numeric_x: bool,
    log_x: bool,
    log_y: bool,
    show_grid: bool,
    keep_custom_yticks: bool = False,
    keep_custom_xticks: bool = False,
) -> None:
    is_journal = preset.key in JOURNAL_PRESET_KEYS
    if is_journal and ax.figure is not None:
        le = ax.figure.get_layout_engine()
        if le is not None and hasattr(le, "set"):
            try:
                pad_pt = 2.8 if preset.min_font_pt >= 14.0 else 1.5
                le.set(w_pad=pad_pt / 72.0, h_pad=pad_pt / 72.0, wspace=0.025, hspace=0.025)
            except Exception:
                pass
    ax.spines["top"].set_visible(preset.box_spines)
    ax.spines["right"].set_visible(preset.box_spines)
    for sp_name in ("left", "bottom", "top", "right"):
        ax.spines[sp_name].set_linewidth(preset.spine_lw)
        ax.spines[sp_name].set_color(INK_DARK)
    maj_len = preset.tick_len if preset.tick_len > 0 else (2.2 if is_journal else (3.2 if preset.key == "compact_85mm" else 4.0))
    tick_pad = 3.2 if preset.min_font_pt >= 14.0 else (1.6 if is_journal else 2.5)
    ax.tick_params(
        axis="both",
        which="major",
        direction=preset.tick_dir,
        top=preset.box_spines,
        right=preset.box_spines,
        width=preset.tick_lw,
        length=maj_len,
        labelsize=preset.tick_pt,
        colors=INK_DARK,
        pad=tick_pad,
    )
    ax.tick_params(
        axis="both",
        which="minor",
        direction=preset.tick_dir,
        top=preset.box_spines,
        right=preset.box_spines,
        width=max(0.45, preset.tick_lw * 0.8) if is_journal else max(0.75, preset.tick_lw * 0.9),
        length=max(1.4, maj_len * 0.55) if is_journal else 2.0,
    )

    if is_numeric_x and not keep_custom_xticks:
        if log_x:
            ax.xaxis.set_major_locator(LogLocator(base=10.0, numticks=preset.max_ticks))
        else:
            ax.xaxis.set_major_locator(MaxNLocator(nbins=preset.max_ticks, min_n_ticks=preset.min_ticks))
            if preset.minor_ticks:
                ax.xaxis.set_minor_locator(AutoMinorLocator(2))
    if not keep_custom_yticks:
        if log_y:
            ax.yaxis.set_major_locator(LogLocator(base=10.0, numticks=preset.max_ticks))
        elif is_journal:
            ax.yaxis.set_major_locator(MaxNLocator(nbins=preset.max_ticks, steps=[1, 2, 5, 10], min_n_ticks=preset.min_ticks))
            if preset.minor_ticks:
                ax.yaxis.set_minor_locator(AutoMinorLocator(2))
        else:
            ax.yaxis.set_major_locator(MaxNLocator(nbins=preset.max_ticks, min_n_ticks=preset.min_ticks))
    elif preset.minor_ticks and not log_y:
        ax.yaxis.set_minor_locator(AutoMinorLocator(2))

    ax.grid(False)
    if show_grid:
        ax.grid(axis="y", which="major", color=GRID_COLOR, linestyle="-", linewidth=0.5 if is_journal else 0.75, alpha=0.65)
    ax.set_axisbelow(True)


# ── Verified fit overlay helper ──────────────────────────────────────────────

def _evaluate_fit_model(
    fit_mode: str,
    verified_fit: dict[str, Any],
    all_x: np.ndarray,
    *,
    compact: bool = False,
) -> tuple[str | None, np.ndarray | None, np.ndarray | None, np.ndarray | None, np.ndarray | None, str]:
    """Return (error_msg, xg, yg, ci_lo, ci_hi, caption_summary)."""
    p = verified_fit.get("params") or {}
    det = verified_fit.get("param_details") or {}
    m = verified_fit.get("metrics") or {}
    r2 = verified_fit.get("r_squared")
    r2_txt = f"R²={float(r2):.3f}" if (r2 is not None and math.isfinite(float(r2))) else ""

    x_lo = float(verified_fit["x_min"]) if verified_fit.get("x_min") is not None else float(np.min(all_x))
    x_hi = float(verified_fit["x_max"]) if verified_fit.get("x_max") is not None else float(np.max(all_x))
    if x_lo > x_hi:
        x_lo, x_hi = x_hi, x_lo
    x_is_log10 = bool(verified_fit.get("x_is_log10", False))
    conf_pct = int(round(float(verified_fit.get("confidence_level", 0.95)) * 100))

    # Determine required parameter signature
    model_key = fit_mode
    if model_key not in ("linear", "exp_decay", "ll4"):
        return (f"Unsupported curve fit mode '{fit_mode}'.", None, None, None, None, "")

    if model_key == "linear":
        if not ("slope" in p and "intercept" in p):
            return ("Verified fit is not a linear OLS model — re-run Linear OLS.", None, None, None, None, "")
        label_name = "Linear OLS"
        s_det = det.get("slope") or {}
        ci_txt = ""
        if s_det.get("ci_low") is not None and s_det.get("ci_high") is not None:
            ci_txt = f"slope={_fmt_num(p['slope'])} ({conf_pct}% CI {_fmt_num(s_det['ci_low'])}–{_fmt_num(s_det['ci_high'])})"
        else:
            ci_txt = f"slope={_fmt_num(p['slope'])}"
        fc = verified_fit.get("fit_curve")
        if fc and fc.get("x") and fc.get("y"):
            xg = np.asarray(fc["x"], dtype=float)
            yg = np.asarray(fc["y"], dtype=float)
            c_lo = np.asarray(fc["ci_low"], dtype=float) if fc.get("ci_low") is not None else None
            c_hi = np.asarray(fc["ci_high"], dtype=float) if fc.get("ci_high") is not None else None
        else:
            xg = np.linspace(x_lo, x_hi, 80)
            yg = p["intercept"] + p["slope"] * xg
            c_lo = c_hi = None

    elif model_key == "exp_decay":
        if not all(k in p for k in ("Y0", "Plateau", "K")):
            return ("Verified fit is not an exponential decay model — re-run Exp decay.", None, None, None, None, "")
        label_name = "Exp decay"
        k_det = det.get("K") or {}
        if k_det.get("ci_low") is not None and k_det.get("ci_high") is not None:
            ci_txt = f"K={_fmt_num(p['K'])} ({conf_pct}% CI {_fmt_num(k_det['ci_low'])}–{_fmt_num(k_det['ci_high'])})"
        else:
            ci_txt = f"K={_fmt_num(p['K'])}"
        fc = verified_fit.get("fit_curve")
        if fc and fc.get("x") and fc.get("y"):
            xg = np.asarray(fc["x"], dtype=float)
            yg = np.asarray(fc["y"], dtype=float)
            c_lo = np.asarray(fc["ci_low"], dtype=float) if fc.get("ci_low") is not None else None
            c_hi = np.asarray(fc["ci_high"], dtype=float) if fc.get("ci_high") is not None else None
        else:
            xg = np.linspace(x_lo, x_hi, 80)
            yg = p["Plateau"] + (p["Y0"] - p["Plateau"]) * np.exp(-p["K"] * xg)
            c_lo = c_hi = None

    else:  # ll4
        if not all(k in p for k in ("bottom", "top", "log10_EC50", "hill_slope")):
            return ("Verified fit is not a 4PL / LL.4 dose–response model — re-run Dose–response.", None, None, None, None, "")
        if not x_is_log10 and x_lo <= 0:
            return ("4PL / LL.4 requires strictly positive X values when x_is_log10=False.", None, None, None, None, "")
        label_name = "4PL (LL.4)"
        ec50 = m.get("EC50")
        ec50_lo = m.get("EC50_ci_low")
        ec50_hi = m.get("EC50_ci_high")
        if ec50 is None and "log10_EC50" in p:
            ec50 = float(10.0 ** p["log10_EC50"])
            ld = det.get("log10_EC50") or {}
            if ld.get("ci_low") is not None and ld.get("ci_high") is not None:
                ec50_lo = float(10.0 ** ld["ci_low"])
                ec50_hi = float(10.0 ** ld["ci_high"])
        if ec50_lo is not None and ec50_hi is not None:
            ci_txt = f"EC50={_fmt_num(ec50)} ({conf_pct}% CI {_fmt_num(ec50_lo)}–{_fmt_num(ec50_hi)})"
        else:
            ci_txt = f"EC50={_fmt_num(ec50)}"
        fc = verified_fit.get("fit_curve")
        if fc and fc.get("x") and fc.get("y"):
            xg = np.asarray(fc["x"], dtype=float)
            yg = np.asarray(fc["y"], dtype=float)
            c_lo = np.asarray(fc["ci_low"], dtype=float) if fc.get("ci_low") is not None else None
            c_hi = np.asarray(fc["ci_high"], dtype=float) if fc.get("ci_high") is not None else None
        else:
            if not x_is_log10 and x_lo > 0:
                lx_g = np.linspace(math.log10(x_lo), math.log10(x_hi), 80)
                xg = np.power(10.0, lx_g)
            else:
                lx_g = np.linspace(x_lo, x_hi, 80)
                xg = lx_g
            yg = p["bottom"] + (p["top"] - p["bottom"]) / (1.0 + np.power(10.0, (p["log10_EC50"] - lx_g) * p["hill_slope"]))
            c_lo = c_hi = None

    line1 = f"Fit: {label_name}, range [{_fmt_num(x_lo)}, {_fmt_num(x_hi)}]"
    tail_parts = [p for p in (ci_txt, r2_txt) if p]
    if compact and tail_parts:
        return (None, xg, yg, c_lo, c_hi, f"{line1}\n{', '.join(tail_parts)}")
    parts = [line1, *tail_parts]
    return (None, xg, yg, c_lo, c_hi, ", ".join(parts))


def _assign_bracket_tiers(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Assign lowest non-overlapping vertical tier to each bracket (preserving explicit tiers)."""
    occupied: dict[int, list[tuple[float, float]]] = {}
    out: list[dict[str, Any]] = []

    def _overlaps(t: int, x1: float, x2: float) -> bool:
        for a1, a2 in occupied.get(t, ()):
            if not (a2 + 0.15 < x1 or x2 + 0.15 < a1):
                return True
        return False

    explicit = [it for it in items if it.get("tier") is not None]
    auto = [it for it in items if it.get("tier") is None]
    for it in explicit:
        t = max(0, int(it["tier"]))
        it = dict(it)
        it["_tier"] = t
        occupied.setdefault(t, []).append((it["_x1"], it["_x2"]))
        out.append(it)

    auto.sort(key=lambda d: (abs(d["_x2"] - d["_x1"]), min(d["_x1"], d["_x2"])))
    for it in auto:
        x1, x2 = it["_x1"], it["_x2"]
        t = 0
        while _overlaps(t, x1, x2):
            t += 1
        it = dict(it)
        it["_tier"] = t
        occupied.setdefault(t, []).append((x1, x2))
        out.append(it)

    out.sort(key=lambda d: (d["_tier"], d["_x1"], d["_x2"]))
    return out


def _resolve_and_draw_brackets(
    ax: Any,
    groups: list[str],
    style: dict[str, Any],
    stat_brackets: list[dict[str, Any]] | None,
    preset: PlotPreset,
    ink_dark: str,
    report: PlotReport,
    *,
    is_journal: bool = False,
) -> bool:
    """Resolve verified/manual comparison brackets, enforce provenance guards, stack & draw."""
    annotations = style.get("stat_annotations")
    has_annotations = isinstance(annotations, list) and len(annotations) > 0
    show_raw = style.get("show_brackets")
    if show_raw is False:
        return False
    if show_raw is None and not has_annotations:
        return False

    g_to_x = {g: float(i) for i, g in enumerate(groups)}
    fmt = str(style.get("bracket_format", "stars_p") or "stars_p")
    hide_ns = bool(style.get("bracket_hide_ns", False))
    line_style = str(style.get("bracket_line_style", "bracket") or "bracket")
    spacing = max(0.5, min(2.5, float(style.get("bracket_spacing", 1.0) or 1.0)))

    candidates: list[dict[str, Any]] = []
    n_stale_hidden = 0
    n_manual = 0
    n_verified = 0

    if has_annotations:
        valid_run_ids = {str(b.get("run_id", "")) for b in (stat_brackets or []) if b.get("run_id")}
        for ann in annotations:
            if not isinstance(ann, dict) or not ann.get("visible", True):
                continue
            g1 = str(ann.get("g1", "")).strip()
            g2 = str(ann.get("g2", "")).strip()
            if not g1 or not g2 or g1 == g2 or g1 not in g_to_x or g2 not in g_to_x:
                continue
            src = str(ann.get("source", "manual") or "manual").lower()
            rid = str(ann.get("run_id", "") or "")
            if src == "verified":
                if rid and rid not in valid_run_ids:
                    n_stale_hidden += 1
                    continue
                n_verified += 1
            else:
                n_manual += 1
            p_val = _safe_p_float(ann.get("p"))
            lbl_raw = str(ann.get("label", "") or "").strip()
            if hide_ns and p_val is not None and p_val >= 0.05 and not lbl_raw:
                continue
            lbl_txt = format_stat_label(p=p_val, label=lbl_raw, fmt=fmt)
            if not lbl_txt:
                continue
            x1, x2 = sorted((g_to_x[g1], g_to_x[g2]))
            tier_raw = ann.get("tier")
            tier_val = int(tier_raw) if tier_raw is not None and str(tier_raw) != "" else None
            try:
                y_off = float(ann.get("y_offset", 0.0) or 0.0)
            except (TypeError, ValueError):
                y_off = 0.0
            candidates.append({
                "g1": g1,
                "g2": g2,
                "_x1": x1,
                "_x2": x2,
                "source": src,
                "p": p_val,
                "label": lbl_txt,
                "tier": tier_val,
                "y_offset": y_off,
            })
    elif stat_brackets:
        for br in stat_brackets:
            g1 = str(br.get("g1", "")).strip()
            g2 = str(br.get("g2", "")).strip()
            if not g1 or not g2 or g1 == g2 or g1 not in g_to_x or g2 not in g_to_x:
                continue
            p_val = _safe_p_float(br.get("p"))
            if hide_ns and p_val is not None and p_val >= 0.05:
                continue
            lbl_txt = format_stat_label(p=p_val, fmt=fmt)
            if not lbl_txt:
                continue
            x1, x2 = sorted((g_to_x[g1], g_to_x[g2]))
            n_verified += 1
            candidates.append({
                "g1": g1,
                "g2": g2,
                "_x1": x1,
                "_x2": x2,
                "source": "verified",
                "p": p_val,
                "label": lbl_txt,
                "tier": None,
                "y_offset": 0.0,
            })

    if n_stale_hidden > 0:
        report.warn(
            f"Verified comparison bracket(s) hidden ({n_stale_hidden}) because linked analysis is stale or unavailable — re-run analysis."
        )
    if n_manual > 0:
        report.warn(
            f"Figure includes {n_manual} manual comparison annotation(s) (not linked to a verified BioStat run)."
        )

    if not candidates:
        report.metadata["n_brackets_drawn"] = 0
        report.metadata["n_verified_brackets"] = 0
        report.metadata["n_manual_brackets"] = 0
        return False

    placed = _assign_bracket_tiers(candidates)
    y_lo, y_hi = ax.get_ylim()
    span = max(y_hi - y_lo, 1e-6)
    base_pad = 0.055
    step_h = (0.145 if preset.key in ("compact_85mm", "journal_90mm", "journal_compact") else 0.125) * spacing
    tick_h = span * (0.028 if preset.key in ("compact_85mm", "journal_90mm", "journal_compact") else 0.024)
    br_lw = max(0.75 if preset.key == "compact_85mm" else 0.65, preset.spine_lw)

    max_top = y_hi
    for it in placed:
        x1, x2 = it["_x1"], it["_x2"]
        t = it["_tier"]
        by = y_hi + span * (base_pad + t * step_h + float(it["y_offset"]))
        if line_style == "line":
            ax.plot([x1, x2], [by + tick_h, by + tick_h], color=ink_dark, lw=br_lw, solid_capstyle="butt", zorder=6)
            lbl_y = by + tick_h + span * 0.012
        else:
            ax.plot(
                [x1, x1, x2, x2],
                [by, by + tick_h, by + tick_h, by],
                color=ink_dark,
                lw=br_lw,
                solid_capstyle="butt",
                zorder=6,
            )
            lbl_y = by + tick_h + span * 0.012
        txt_artist = ax.text(
            (x1 + x2) / 2.0,
            lbl_y,
            it["label"],
            ha="center",
            va="bottom",
            fontsize=preset.annot_pt,
            color=ink_dark,
            zorder=7,
        )
        if preset.text_halo:
            txt_artist.set_path_effects([patheffects.withStroke(linewidth=2.0, foreground="#ffffff")])
        max_top = max(max_top, lbl_y + span * 0.085)

    ax.set_ylim(y_lo, max(max_top, y_hi + span * (0.12 + step_h)))
    report.metadata["n_brackets_drawn"] = len(placed)
    report.metadata["n_verified_brackets"] = sum(1 for it in placed if it["source"] == "verified")
    report.metadata["n_manual_brackets"] = sum(1 for it in placed if it["source"] != "verified")
    report.metadata["bracket_tiers"] = {f"{it['g1']} vs {it['g2']}": it["_tier"] for it in placed}
    return True


# ── S10.4 Hierarchical helpers (beeswarm, KDE half-violin, ICC variance) ─────

def _beeswarm_offsets(
    y_vals: np.ndarray,
    max_half_width: float = 0.11,
    n_bins: int = 18,
    *,
    y_span: tuple[float, float] | None = None,
) -> np.ndarray:
    """Deterministic, non-overlapping symmetrical horizontal offsets for replicates."""
    arr = np.asarray(y_vals, dtype=float)
    n = len(arr)
    if n <= 1:
        return np.zeros(n, dtype=float)
    if y_span is not None and y_span[1] > y_span[0]:
        lo, hi = float(y_span[0]), float(y_span[1])
    else:
        lo, hi = float(np.nanmin(arr)), float(np.nanmax(arr))
    span = max(hi - lo, 1e-12)
    offsets = np.zeros(n, dtype=float)
    bins: dict[int, list[int]] = {}
    for idx, val in enumerate(arr):
        if not math.isfinite(val):
            continue
        b = int(round((val - lo) / span * max(n_bins - 1, 1)))
        bins.setdefault(b, []).append(idx)
    for idxs in bins.values():
        k = len(idxs)
        if k == 1:
            offsets[idxs[0]] = 0.0
            continue
        step = min(0.036, (2.0 * max_half_width) / max(k - 1, 1))
        # Fan symmetrically around 0: [0, -s, +s, -2s, +2s, ...]
        order = sorted(idxs, key=lambda i: float(arr[i]))
        for rank, orig_i in enumerate(order):
            if k % 2 == 1:
                pos = (rank - k // 2) * step
            else:
                pos = (rank - (k - 1) / 2.0) * step
            offsets[orig_i] = max(-max_half_width, min(max_half_width, pos))
    return offsets


def _draw_half_violin(
    ax: Any,
    x_center: float,
    values: np.ndarray,
    color: str,
    *,
    width: float = 0.19,
    side: str = "left",
    edge_lw: float = 0.65,
    alpha: float = 0.16,
    zorder: int = 1,
) -> bool:
    """Draw a subtle KDE half-violin density envelope when `len(values) >= 4`."""
    fin = np.asarray(values, dtype=float)
    fin = fin[np.isfinite(fin)]
    if len(fin) < 4 or float(np.std(fin)) <= 1e-12:
        return False
    try:
        kde = stats.gaussian_kde(fin)
        lo, hi = float(np.min(fin)), float(np.max(fin))
        pad = 0.08 * max(hi - lo, 1e-9)
        grid = np.linspace(lo - pad, hi + pad, 64)
        dens = kde(grid)
    except Exception:
        return False
    dmax = float(np.max(dens))
    if dmax <= 0 or not math.isfinite(dmax):
        return False
    norm_w = (dens / dmax) * width
    xs = (x_center - norm_w) if side == "left" else (x_center + norm_w)
    ax.fill_betweenx(
        grid,
        x_center,
        xs,
        facecolor=to_rgba(color, alpha),
        edgecolor=to_rgba(color, min(0.75, alpha + 0.35)),
        linewidth=edge_lw,
        zorder=zorder,
    )
    return True


def _compute_hierarchy_metrics(
    df_valid: pd.DataFrame,
    group_col: str,
    unit_col: str,
    y_col: str,
) -> dict[str, Any]:
    """Compute nested design balance & one-way random-effects ICC across (group, unit)."""
    if df_valid.empty or unit_col not in df_valid.columns or y_col not in df_valid.columns:
        return {}
    work = df_valid.copy()
    work["_y"] = pd.to_numeric(work[y_col], errors="coerce")
    work = work.dropna(subset=["_y", unit_col])
    if work.empty:
        return {}

    cell_keys = work[unit_col].astype(str)
    if group_col in work.columns:
        cell_keys = work[group_col].astype(str) + "||" + cell_keys
    counts = work.groupby(cell_keys).size().to_numpy(dtype=float)
    n_obs = int(len(work))
    n_units = int(work[unit_col].astype(str).nunique())
    n_cells = int(len(counts))
    min_c = int(np.min(counts)) if n_cells else 0
    max_c = int(np.max(counts)) if n_cells else 0
    med_c = float(np.median(counts)) if n_cells else 0.0
    imbalance = float(max_c / max(min_c, 1)) if n_cells else 1.0

    # One-way random-effects variance components within each group cell
    between_var = 0.0
    within_var = 0.0
    icc: float | None = None
    if n_cells >= 2 and n_obs > n_cells:
        groups_y = [g["_y"].to_numpy(dtype=float) for _, g in work.groupby(cell_keys)]
        grand_mean = float(work["_y"].mean())
        ss_between = sum(len(a) * (float(np.mean(a)) - grand_mean) ** 2 for a in groups_y)
        ss_within = sum(float(np.sum((a - float(np.mean(a))) ** 2)) for a in groups_y)
        df_b = max(n_cells - 1, 1)
        df_w = max(n_obs - n_cells, 1)
        ms_b = ss_between / df_b
        ms_w = ss_within / df_w
        sum_n = float(np.sum(counts))
        sum_n2 = float(np.sum(counts ** 2))
        k0 = (sum_n - (sum_n2 / max(sum_n, 1e-12))) / df_b
        var_b = max(0.0, (ms_b - ms_w) / max(k0, 1e-12))
        var_w = max(0.0, ms_w)
        between_var = var_b
        within_var = var_w
        denom = var_b + var_w
        icc = float(max(0.0, min(1.0, var_b / denom))) if denom > 0 else 0.0

    return {
        "unit_col": unit_col,
        "n_units": n_units,
        "n_unit_group_cells": n_cells,
        "n_obs": n_obs,
        "min_obs_per_unit": min_c,
        "median_obs_per_unit": round(med_c, 2),
        "max_obs_per_unit": max_c,
        "imbalance_ratio": round(imbalance, 2),
        "between_unit_sd": round(math.sqrt(between_var), 4),
        "within_unit_sd": round(math.sqrt(within_var), 4),
        "icc": round(icc, 4) if icc is not None else None,
    }


def _nice_scale_step(span: float, frac: float = 0.22) -> float:
    """Pick a clean 1-2-5 magnitude for electrophysiology L-shaped scale bars."""
    target = max(abs(span) * frac, 1e-12)
    exp = math.floor(math.log10(target))
    base = 10.0 ** exp
    ratio = target / base
    if ratio < 1.5:
        return 1.0 * base
    if ratio < 3.5:
        return 2.0 * base
    if ratio < 7.5:
        return 5.0 * base
    return 10.0 * base


# ── S10.6 Cardiac Physiology Toolkit renderers ───────────────────────────────

def _render_kinetic_trace(
    ax: Any,
    title: str,
    df: pd.DataFrame,
    cols: list[ColumnMeta],
    st: dict[str, Any],
    preset: PlotPreset,
    palette: list[str],
    ink_dark: str,
    report: PlotReport,
    calc_err: Any,
    err_short: str,
    *,
    is_journal: bool,
    show_title: bool,
    safe_title: str,
    x_ov: str,
    ycol: str,
    gcol: str | None,
    scol: str | None,
    xlabel_ov: str,
    ylabel_ov: str,
    x_unit: str,
    y_unit: str,
    show_legend_req: bool,
    alpha: float,
) -> tuple[bool, bool, dict[str, Any], list[Line2D] | None, list[str], bool]:
    """Render ensemble kinetic trace (Mean ± SEM/SD/CI ribbon + optional L-scale, pacing, drug bar)."""
    xcol = _resolve_x_col(df, cols, ycol, x_ov)
    if not xcol:
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        _draw_notice(ax, "Kinetic trace requires a numeric Time/X column.", preset, is_error=True)
        report.block("Missing numeric X column for kinetic trace.")
        return True, False, {}, None, [], False

    val_cols = [c.name for c in cols if c.role == ColumnRole.VALUE and c.name != xcol and c.name in df.columns]
    subunit_cols = [c.name for c in cols if c.role == ColumnRole.SUBUNIT and c.name in df.columns]
    trace_col = str(st.get("unit_col", "") or "").strip() or (subunit_cols[0] if subunit_cols else (scol or ""))

    # Support wide multi-trace tables (X + Trace_1 + Trace_2 + ...) cleanly
    if not gcol and len(val_cols) >= 2 and not st.get("y_col"):
        melted_rows: list[dict[str, Any]] = []
        for vc in val_cols:
            xs_c = pd.to_numeric(df[xcol], errors="coerce")
            ys_c = pd.to_numeric(df[vc], errors="coerce")
            for xv, yv in zip(xs_c, ys_c):
                if pd.notna(xv):
                    melted_rows.append({"_x": float(xv), "_y": float(yv) if pd.notna(yv) else np.nan, "_grp": "Ensemble", "_tr": vc})
        work = pd.DataFrame(melted_rows)
        grp_col_eff = "_grp"
        trace_col_eff = "_tr"
    else:
        work = df.copy()
        work["_x"] = pd.to_numeric(work[xcol], errors="coerce")
        work["_y"] = pd.to_numeric(work[ycol], errors="coerce")
        work = work.dropna(subset=["_x"]).copy()
        grp_col_eff = gcol if (gcol and gcol in work.columns and work[gcol].notna().any()) else ""
        trace_col_eff = trace_col if (trace_col and trace_col in work.columns) else ""

    valid_pairs = work.dropna(subset=["_y"])
    if valid_pairs.empty:
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        _draw_notice(ax, "No numeric kinetic trace pairs (X, Y) found.", preset, is_error=True)
        report.block("No valid numeric pairs for kinetic trace.")
        return True, False, {}, None, [], False

    show_indiv = bool(st.get("show_individual_traces", True))
    scale_bar_mode = bool(st.get("scale_bar_mode", False))
    series_names = list(dict.fromkeys(work[grp_col_eff].dropna().astype(str).tolist())) if grp_col_eff else ["Trace"]
    legend_handles: list[Line2D] = []
    footnotes: list[str] = []

    all_x_vals = valid_pairs["_x"].to_numpy(dtype=float)
    all_y_vals = valid_pairs["_y"].to_numpy(dtype=float)
    y_min_plot = float(np.nanmin(all_y_vals))
    y_max_plot = float(np.nanmax(all_y_vals))
    n_traces_total = 0

    for gi, sname in enumerate(series_names):
        sub = work[work[grp_col_eff].astype(str) == sname] if grp_col_eff else work
        if sub.empty:
            continue
        col_c = palette[gi % len(palette)]
        ls = LINESTYLE_CYCLE[gi % len(LINESTYLE_CYCLE)] if preset.bw_linestyles else "-"

        # Draw subtle individual cell/heart traces behind ensemble ribbon
        if show_indiv and trace_col_eff and trace_col_eff in sub.columns:
            t_ids = list(dict.fromkeys(sub[trace_col_eff].dropna().astype(str).tolist()))
            if len(t_ids) >= 2:
                for tid in t_ids:
                    tsub = sub[sub[trace_col_eff].astype(str) == tid].sort_values("_x", kind="mergesort")
                    ax.plot(
                        tsub["_x"].to_numpy(dtype=float),
                        tsub["_y"].to_numpy(dtype=float),
                        color=col_c,
                        lw=max(0.55, preset.pair_lw * 0.72),
                        alpha=0.28,
                        zorder=2,
                    )
                n_traces_total += len(t_ids)

        # Aggregate Mean ± SEM/SD/CI at each X point
        gx = sub.groupby("_x", sort=True)["_y"]
        xs_u: list[float] = []
        ms_u: list[float] = []
        es_u: list[float] = []
        for xv, grp_s in gx:
            arr = grp_s.to_numpy(dtype=float)
            fin = arr[np.isfinite(arr)]
            if len(fin) == 0:
                xs_u.append(float(xv))
                ms_u.append(np.nan)
                es_u.append(np.nan)
            else:
                xs_u.append(float(xv))
                ms_u.append(float(np.mean(fin)))
                es_u.append(float(calc_err(fin)))
        xa = np.asarray(xs_u, dtype=float)
        ma = np.asarray(ms_u, dtype=float)
        ea = np.asarray(es_u, dtype=float)
        has_err = bool(np.any(np.isfinite(ea) & (ea > 0)))
        if has_err:
            lo_b = ma - np.nan_to_num(ea, nan=0.0)
            hi_b = ma + np.nan_to_num(ea, nan=0.0)
            ax.fill_between(xa, lo_b, hi_b, color=col_c, alpha=0.22, linewidth=0.0, zorder=3)
            y_min_plot = min(y_min_plot, float(np.nanmin(lo_b)))
            y_max_plot = max(y_max_plot, float(np.nanmax(hi_b)))
        ax.plot(xa, ma, color=col_c, linestyle=ls, lw=preset.data_lw, alpha=min(alpha + 0.08, 1.0), label=sname, zorder=4)
        legend_handles.append(Line2D([], [], color=col_c, linestyle=ls, lw=preset.data_lw, label=sname))

    x_lo, x_hi = float(np.nanmin(all_x_vals)), float(np.nanmax(all_x_vals))
    x_span = max(x_hi - x_lo, 1e-9)
    y_span = max(y_max_plot - y_min_plot, 1e-9)

    # Optional electrical pacing stimulus markers
    pacing_hz_raw = st.get("pacing_hz")
    pacing_times_raw = st.get("pacing_times")
    pacing_ts: list[float] = []
    if isinstance(pacing_times_raw, (list, tuple)) and pacing_times_raw:
        for t in pacing_times_raw:
            try:
                tv = float(t)
                if math.isfinite(tv) and x_lo <= tv <= x_hi:
                    pacing_ts.append(tv)
            except (TypeError, ValueError):
                continue
    elif pacing_hz_raw is not None and str(pacing_hz_raw).strip() != "":
        try:
            hz = float(pacing_hz_raw)
            if hz > 0 and math.isfinite(hz):
                is_ms = ("ms" in x_unit.lower()) or xcol.lower().endswith("_ms")
                period = (1000.0 / hz) if is_ms else (1.0 / hz)
                if period > x_span / 80.0:
                    cur = x_lo
                    while cur <= x_hi + 1e-9 and len(pacing_ts) < 60:
                        pacing_ts.append(cur)
                        cur += period
                footnotes.append(f"Pacing {hz:g} Hz")
        except (TypeError, ValueError):
            pass
    if pacing_ts:
        tick_y = y_min_plot - y_span * 0.09
        ax.scatter(
            pacing_ts,
            [tick_y] * len(pacing_ts),
            marker="^",
            s=max(16.0, preset.marker_size * 0.45),
            color=ink_dark,
            zorder=5,
            clip_on=False,
        )
        y_min_plot = min(y_min_plot, tick_y - y_span * 0.04)
        report.metadata["pacing_events"] = len(pacing_ts)

    # Optional drug perfusion horizontal bar
    drug_label = str(st.get("drug_label", "") or "").strip()
    if drug_label:
        d_start = st.get("drug_start")
        d_end = st.get("drug_end")
        try:
            ds = float(d_start) if d_start is not None and str(d_start).strip() != "" else (x_lo + 0.25 * x_span)
            de = float(d_end) if d_end is not None and str(d_end).strip() != "" else (x_lo + 0.75 * x_span)
        except (TypeError, ValueError):
            ds, de = x_lo + 0.25 * x_span, x_lo + 0.75 * x_span
        if de > ds:
            bar_y = y_max_plot + y_span * 0.09
            ax.plot([ds, de], [bar_y, bar_y], color=ink_dark, lw=max(1.5, preset.mean_lw * 1.25), solid_capstyle="butt", zorder=6)
            d_txt = ax.text(
                0.5 * (ds + de),
                bar_y + y_span * 0.03,
                drug_label,
                ha="center",
                va="bottom",
                fontsize=preset.annot_pt,
                fontweight="bold",
                color=ink_dark,
                zorder=7,
            )
            if preset.text_halo:
                d_txt.set_path_effects([patheffects.withStroke(linewidth=2.0, foreground="#ffffff")])
            y_max_plot = max(y_max_plot, bar_y + y_span * 0.16)
            footnotes.append(f"Perfusion: {drug_label} ({ds:g}–{de:g})")
            report.metadata["drug_perfusion"] = {"label": drug_label, "start": ds, "end": de}

    ax.set_xlim(x_lo - x_span * 0.02, x_hi + x_span * 0.03)
    ax.set_ylim(y_min_plot - y_span * 0.06, y_max_plot + y_span * 0.08)

    if scale_bar_mode:
        # Electrophysiology L-shaped calibration scale bar (hides standard spines/ticks)
        dx_raw = st.get("scale_bar_x")
        dy_raw = st.get("scale_bar_y")
        dx = float(dx_raw) if (dx_raw is not None and str(dx_raw).strip() != "") else _nice_scale_step(x_span, 0.22)
        dy = float(dy_raw) if (dy_raw is not None and str(dy_raw).strip() != "") else _nice_scale_step(y_span, 0.28)
        cur_ylo, cur_yhi = ax.get_ylim()
        x0 = x_hi - dx - x_span * 0.02
        y0 = cur_ylo + (cur_yhi - cur_ylo) * 0.12
        sb_lw = max(1.15, preset.spine_lw * 1.35)
        ax.plot([x0, x0 + dx], [y0, y0], color=ink_dark, lw=sb_lw, solid_capstyle="butt", zorder=8)
        ax.plot([x0 + dx, x0 + dx], [y0, y0 + dy], color=ink_dark, lw=sb_lw, solid_capstyle="butt", zorder=8)
        xu_lbl = x_unit or ("ms" if xcol.lower().endswith("_ms") else ("s" if xcol.lower().endswith("_s") else ""))
        yu_lbl = y_unit or ("ΔF/F₀" if "df_f0" in ycol.lower() else "")
        lx_txt = f"{_fmt_num(dx)} {xu_lbl}".strip()
        ly_txt = f"{_fmt_num(dy)} {yu_lbl}".strip()
        if is_journal:
            lx_txt = _sanitize_arial_text(lx_txt)
            ly_txt = _sanitize_arial_text(ly_txt)
        ax.text(x0 + dx * 0.5, y0 - (cur_yhi - cur_ylo) * 0.035, lx_txt, ha="center", va="top", fontsize=preset.annot_pt, color=ink_dark, zorder=8)
        ax.text(x0 + dx - x_span * 0.02, y0 + dy * 0.5, ly_txt, ha="right", va="center", fontsize=preset.annot_pt, color=ink_dark, zorder=8)
        for sp_name in ("left", "bottom", "top", "right"):
            ax.spines[sp_name].set_visible(False)
        ax.set_xticks([])
        ax.set_yticks([])
        ax.set_xlabel("")
        ax.set_ylabel("")
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        report.metadata["scale_bar_mode"] = True
        report.metadata["scale_bar"] = {"dx": dx, "dy": dy, "x_unit": xu_lbl, "y_unit": yu_lbl}
    else:
        xlab = _format_axis_label(xcol, xlabel_ov, x_unit, ptype="xy_line", sanitize_arial=is_journal)
        ylab = _format_axis_label(ycol, ylabel_ov, y_unit, ptype="xy_line", sanitize_arial=is_journal)
        _set_axis_label_with_note(ax, xlab, footnotes, preset)
        ax.set_ylabel(ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)

    show_leg = bool(show_legend_req or len(series_names) >= 2)
    leg_kw: dict[str, Any] = {
        "frameon": False,
        "fontsize": preset.legend_pt,
        "loc": "upper right",
        "borderaxespad": 0.55 if preset.box_spines else 0.25,
        "handlelength": 1.4,
    }
    report.metadata["n_series"] = len(series_names)
    report.metadata["n_points"] = int(len(valid_pairs))
    report.metadata["n_traces"] = n_traces_total
    return True, show_leg, leg_kw, legend_handles, footnotes, (not scale_bar_mode)


def _render_spark_rate(
    ax: Any,
    df: pd.DataFrame,
    cols: list[ColumnMeta],
    st: dict[str, Any],
    preset: PlotPreset,
    palette: list[str],
    ink_dark: str,
    report: PlotReport,
    calc_err: Any,
    err_short: str,
    stat_brackets: list[dict[str, Any]] | None,
    *,
    is_journal: bool,
    show_title: bool,
    safe_title: str,
    ycol: str,
    gcol: str | None,
    scol: str | None,
    xlabel_ov: str,
    ylabel_ov: str,
    y_unit: str,
    proof_mode: str,
) -> tuple[bool, bool, dict[str, Any], list[Line2D] | None, bool]:
    """Render normalized event / Ca²⁺ spark rate (count / exposure_offset), preserving zero cells."""
    off_ov = str(st.get("offset_col", "") or "").strip()
    off_cols = [c.name for c in cols if c.role == ColumnRole.OFFSET and c.name in df.columns]
    offset_col = off_ov if (off_ov and off_ov in df.columns) else (off_cols[0] if off_cols else "")
    if not offset_col:
        _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        _draw_notice(
            ax,
            "Spark / event rate requires an Exposure Offset column\n(assign 'Exposure offset' role or select Offset col).",
            preset,
            is_error=True,
        )
        report.block("Normalized event/spark rate requires an Exposure Offset column (role='offset' or offset_col).")
        return True, False, {}, None, False

    work = df.copy()
    work["_cnt"] = pd.to_numeric(work[ycol], errors="coerce")
    work["_exp"] = pd.to_numeric(work[offset_col], errors="coerce")
    work = work.dropna(subset=["_cnt", "_exp"]).copy()
    if work.empty:
        _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        _draw_notice(ax, "No valid (Count, Exposure) rows found.", preset, is_error=True)
        report.block("No valid (count, exposure) pairs for spark_rate.")
        return True, False, {}, None, False

    if (work["_exp"] <= 0).any():
        report.block("Exposure offset must be strictly positive (> 0).")
        _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
        _draw_notice(ax, "Exposure offset contains ≤ 0 values.\nFix exposure column before plotting rates.", preset, is_error=True)
        return True, False, {}, None, False
    if (work["_cnt"] < 0).any():
        report.block("Event counts cannot be negative.")
        _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
        _draw_notice(ax, "Event count contains negative values.", preset, is_error=True)
        return True, False, {}, None, False

    scale = float(st.get("rate_scale", 1.0) or 1.0)
    work["_rate"] = (work["_cnt"] / work["_exp"]) * scale

    n_zero = int((work["_cnt"] == 0).sum())
    n_total = int(len(work))
    pct_zero = 100.0 * n_zero / max(n_total, 1)
    total_events = float(work["_cnt"].sum())
    total_exposure = float(work["_exp"].sum())

    if gcol and gcol in work.columns and work[gcol].notna().any():
        groups = list(dict.fromkeys(work[gcol].dropna().astype(str).tolist()))
        grp_series = work[gcol].astype(str)
    else:
        groups = [ycol]
        work["_grp"] = ycol
        grp_series = work["_grp"]

    has_units = bool(scol and scol in work.columns and work[scol].dropna().nunique() >= 2)
    rate_unit_agg = str(st.get("rate_unit_agg", "exposure_weighted") or "exposure_weighted")
    pt_size = float(st.get("point_size", preset.marker_size))
    stroke_scale = max(1.0, preset.spine_lw / 0.65)
    sq_lw = round(0.70 * stroke_scale, 2)
    dia_lw = round(0.75 * stroke_scale, 2)
    y_span_all = (float(work["_rate"].min()), float(work["_rate"].max()))
    if y_span_all[1] <= y_span_all[0]:
        y_span_all = (0.0, max(1.0, y_span_all[1] * 1.2))

    xtick_labels: list[str] = []
    legend_handles: list[Line2D] = []
    sp_pal = [apply_proofing_color(c, proof_mode) for c in (JOURNAL_SUPERPLOT_PALETTE if is_journal else palette)]

    if has_units and scol:
        units = list(dict.fromkeys(work[scol].dropna().astype(str).tolist()))
        u_colors = {u: sp_pal[i % len(sp_pal)] for i, u in enumerate(units)}
        for gi, g in enumerate(groups):
            sub = work[grp_series == g]
            offs = _beeswarm_offsets(sub["_rate"].to_numpy(dtype=float), max_half_width=0.11, y_span=y_span_all)
            sub_u_vals = sub[scol].astype(str).tolist()
            for r_i, (yv, uv, ox) in enumerate(zip(sub["_rate"].to_numpy(dtype=float), sub_u_vals, offs)):
                ax.scatter(
                    [gi + ox],
                    [yv],
                    s=max(18.0, pt_size * 0.56),
                    marker="s",
                    facecolor=to_rgba(u_colors.get(uv, sp_pal[0]), 0.34),
                    edgecolor=u_colors.get(uv, sp_pal[0]),
                    linewidths=sq_lw,
                    zorder=3,
                )
            unit_rates: list[float] = []
            for u in units:
                usub = sub[sub[scol].astype(str) == u]
                if usub.empty:
                    continue
                if rate_unit_agg == "mean":
                    urate = float(usub["_rate"].mean())
                else:
                    urate = float(usub["_cnt"].sum() / usub["_exp"].sum()) * scale
                unit_rates.append(urate)
                ax.scatter(
                    [gi],
                    [urate],
                    color=u_colors[u],
                    s=pt_size * 1.12,
                    marker="D",
                    edgecolor=ink_dark,
                    linewidths=dia_lw,
                    zorder=4,
                )
            if unit_rates:
                ua = np.asarray(unit_rates, dtype=float)
                m_val = float(np.mean(ua))
                err = calc_err(ua)
                sx = gi + 0.23
                if err > 0:
                    ax.errorbar([sx], [m_val], yerr=[err], color=ink_dark, elinewidth=preset.err_lw, capsize=preset.capsize, capthick=preset.err_lw, fmt="none", zorder=3)
                ax.hlines(m_val, sx - 0.075, sx + 0.075, color=ink_dark, lw=preset.mean_lw, zorder=3)
            n_g_zero = int((sub["_cnt"] == 0).sum())
            z_tag = f", {n_g_zero} zero" if n_g_zero > 0 else ""
            xtick_labels.append(f"{g}\n(N={len(unit_rates)}, {len(sub)} obs{z_tag})")

        dia_ms = round(max(5.0, math.sqrt(pt_size * 1.12) * 0.90), 2)
        sq_ms = round(max(3.9, math.sqrt(max(18.0, pt_size * 0.56)) * 0.88), 2)
        legend_handles = [
            Line2D([], [], ls="none", marker="D", markersize=dia_ms, markerfacecolor=u_colors[u], markeredgecolor=ink_dark, markeredgewidth=dia_lw, label=_expand_unit_legend_label(u, scol))
            for u in units[:6]
        ] + [
            Line2D([], [], ls="none", marker="s", markersize=sq_ms, markerfacecolor=to_rgba("#64748b", 0.34), markeredgecolor="#475569", markeredgewidth=sq_lw, label="Cell rate (incl. 0)"),
            Line2D([], [], color=ink_dark, lw=preset.mean_lw, marker="|", markersize=round(max(5.4, preset.legend_pt * 0.80), 2), markeredgewidth=preset.err_lw, label=f"Mean ± {err_short}"),
        ]
        ax.set_xlim(-0.32, len(groups) - 1 + 0.42)
    else:
        for gi, g in enumerate(groups):
            sub = work[grp_series == g]
            ys = sub["_rate"].to_numpy(dtype=float)
            col_c = palette[gi % len(palette)]
            offs = _beeswarm_offsets(ys, max_half_width=0.14, y_span=y_span_all)
            ax.scatter(gi + offs, ys, s=pt_size * 0.82, marker=MARKER_CYCLE[gi % len(MARKER_CYCLE)], color=col_c, edgecolor="#ffffff", linewidth=0.65, alpha=0.88, zorder=3)
            if len(ys) > 0:
                m_val = float(np.mean(ys))
                err = calc_err(ys)
                ax.plot([gi - preset.mean_half_width, gi + preset.mean_half_width], [m_val, m_val], color=ink_dark, lw=preset.mean_lw, zorder=4)
                if err > 0:
                    ax.errorbar([gi], [m_val], yerr=[err], color=ink_dark, elinewidth=preset.err_lw, capsize=preset.capsize, capthick=preset.err_lw, fmt="none", zorder=4)
            xtick_labels.append(f"{g}\n(n={len(ys)})")
        ax.set_xlim(-0.42, len(groups) - 1 + 0.42)

    cur_lo, cur_hi = ax.get_ylim()
    ax.set_ylim(-0.04 * max(cur_hi, 1.0), max(cur_hi * 1.12, 1.0))
    ax.axhline(0.0, color="#94a3b8", lw=max(0.5, preset.spine_lw * 0.65), linestyle=":", zorder=1)
    ax.set_xticks(np.arange(len(groups), dtype=float))
    ax.set_xticklabels(xtick_labels, fontsize=preset.tick_pt, color=ink_dark)

    if ylabel_ov:
        ylab = _format_axis_label(ycol, ylabel_ov, y_unit, sanitize_arial=is_journal)
    elif "100um" in offset_col.lower():
        ylab = "Spark rate (events / 100 µm·s)"
    else:
        ylab = f"{ycol} rate (events / {offset_col.replace('_', ' ')})"
    ax.set_ylabel(_sanitize_arial_text(ylab) if is_journal else ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
    _set_axis_label_with_note(ax, xlabel_ov, [f"Zeros kept: {n_zero}/{n_total} ({pct_zero:.0f}%)"] if (n_zero > 0 and not is_journal) else [], preset)
    ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=6.0)

    _resolve_and_draw_brackets(ax, groups, st, stat_brackets, preset, ink_dark, report, is_journal=is_journal)
    report.metadata.update({
        "groups": list(groups),
        "n_obs": n_total,
        "n_units": int(work[scol].nunique()) if (has_units and scol) else None,
        "unit_col": scol if has_units else None,
        "offset_col": offset_col,
        "n_zero_cells": n_zero,
        "pct_zero_cells": round(pct_zero, 1),
        "total_events": total_events,
        "total_exposure": total_exposure,
        "rate_unit_agg": rate_unit_agg,
    })
    leg_kw = {
        "frameon": False,
        "fontsize": preset.legend_pt,
        "loc": "best",
        "handlelength": 1.25,
        "borderaxespad": 0.55 if preset.box_spines else 0.22,
        "handletextpad": 0.45,
        "labelspacing": 0.28,
    }
    return True, bool(legend_handles), leg_kw, (legend_handles or None), False


def _render_bland_altman(
    ax: Any,
    df: pd.DataFrame,
    cols: list[ColumnMeta],
    st: dict[str, Any],
    preset: PlotPreset,
    palette: list[str],
    ink_dark: str,
    report: PlotReport,
    *,
    is_journal: bool,
    show_title: bool,
    safe_title: str,
    x_ov: str,
    y_ov: str,
    gcol: str | None,
    scol: str | None,
    xlabel_ov: str,
    ylabel_ov: str,
    y_unit: str,
) -> bool:
    """Render Bland–Altman agreement plot (Bias ± 1.96 SD LoA with 95% CI bands)."""
    val_cols = [c.name for c in cols if c.role == ColumnRole.VALUE and c.name in df.columns]
    off_ov = str(st.get("offset_col", "") or "").strip()
    a_name = ""
    b_name = ""
    pair_a: np.ndarray | None = None
    pair_b: np.ndarray | None = None
    unit_labels: list[str] | None = None

    if x_ov and y_ov and x_ov in df.columns and y_ov in df.columns and x_ov != y_ov:
        a_name, b_name = x_ov, y_ov
        sub = pd.DataFrame({"_a": pd.to_numeric(df[a_name], errors="coerce"), "_b": pd.to_numeric(df[b_name], errors="coerce")}).dropna()
        pair_a, pair_b = sub["_a"].to_numpy(dtype=float), sub["_b"].to_numpy(dtype=float)
    elif y_ov and off_ov and y_ov in df.columns and off_ov in df.columns and y_ov != off_ov:
        a_name, b_name = y_ov, off_ov
        sub = pd.DataFrame({"_a": pd.to_numeric(df[a_name], errors="coerce"), "_b": pd.to_numeric(df[b_name], errors="coerce")}).dropna()
        pair_a, pair_b = sub["_a"].to_numpy(dtype=float), sub["_b"].to_numpy(dtype=float)
    elif len(val_cols) >= 2:
        a_name, b_name = val_cols[0], val_cols[1]
        sub = pd.DataFrame({"_a": pd.to_numeric(df[a_name], errors="coerce"), "_b": pd.to_numeric(df[b_name], errors="coerce")}).dropna()
        pair_a, pair_b = sub["_a"].to_numpy(dtype=float), sub["_b"].to_numpy(dtype=float)
    elif scol and gcol and val_cols:
        vc = val_cols[0]
        w = df[[scol, gcol, vc]].copy()
        w["_y"] = pd.to_numeric(w[vc], errors="coerce")
        w = w.dropna(subset=[scol, gcol, "_y"])
        g_levels = list(dict.fromkeys(w[gcol].astype(str).tolist()))
        if len(g_levels) >= 2:
            a_name, b_name = g_levels[0], g_levels[1]
            grp_counts = w.groupby([scol, gcol]).size()
            if not grp_counts.empty and int(grp_counts.max()) > 1:
                report.warn(f"Multiple observations per ({scol}, {gcol}) averaged explicitly to {scol} means for Bland–Altman.")
            piv = w.pivot_table(index=scol, columns=gcol, values="_y", aggfunc="mean")
            if a_name in piv.columns and b_name in piv.columns:
                piv = piv[[a_name, b_name]].dropna()
                pair_a = piv[a_name].to_numpy(dtype=float)
                pair_b = piv[b_name].to_numpy(dtype=float)
                unit_labels = [str(idx) for idx in piv.index]

    if pair_a is None or pair_b is None or len(pair_a) < 3:
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        _draw_notice(ax, "Bland–Altman requires ≥ 3 paired observations\nfrom 2 numeric columns or 2-level paired Subject table.", preset, is_error=True)
        report.block("Bland–Altman requires at least 3 paired observations.")
        return True

    means = 0.5 * (pair_a + pair_b)
    ba_percent = bool(st.get("ba_percent", False))
    if ba_percent:
        safe_m = np.where(np.abs(means) > 1e-12, means, np.nan)
        diffs = 100.0 * (pair_b - pair_a) / safe_m
        ok_m = np.isfinite(diffs) & np.isfinite(means)
        means, diffs = means[ok_m], diffs[ok_m]
        if len(diffs) < 3:
            _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
            _draw_notice(ax, "Bland–Altman % difference has < 3 non-zero means.", preset, is_error=True)
            report.block("Bland–Altman % difference has fewer than 3 valid pairs.")
            return True
    else:
        diffs = pair_b - pair_a

    n = len(diffs)
    bias = float(np.mean(diffs))
    sd_d = float(np.std(diffs, ddof=1))
    loa_hi = bias + 1.96 * sd_d
    loa_lo = bias - 1.96 * sd_d
    t_crit = float(stats.t.ppf(0.975, df=max(n - 1, 1)))
    se_bias = sd_d / math.sqrt(n)
    se_loa = sd_d * math.sqrt(3.0 / n)

    m_min, m_max = float(np.min(means)), float(np.max(means))
    m_span = max(m_max - m_min, 1e-9)
    x_left = m_min - 0.06 * m_span
    x_right = m_max + 0.06 * m_span
    x_plot_right = m_max + 0.34 * m_span

    if bool(st.get("ba_show_ci", True)):
        ax.fill_between([x_left, x_right], bias - t_crit * se_bias, bias + t_crit * se_bias, color=palette[0], alpha=0.14, lw=0, zorder=1)
        ax.fill_between([x_left, x_right], loa_hi - t_crit * se_loa, loa_hi + t_crit * se_loa, color=palette[1], alpha=0.12, lw=0, zorder=1)
        ax.fill_between([x_left, x_right], loa_lo - t_crit * se_loa, loa_lo + t_crit * se_loa, color=palette[1], alpha=0.12, lw=0, zorder=1)

    ax.plot([x_left, x_right], [0.0, 0.0], color="#94a3b8", lw=max(0.6, preset.spine_lw * 0.75), linestyle=":", zorder=2)
    ax.plot([x_left, x_right], [bias, bias], color=palette[0], lw=preset.mean_lw, linestyle="-", zorder=3)
    ax.plot([x_left, x_right], [loa_hi, loa_hi], color=palette[1], lw=preset.data_lw, linestyle="--", zorder=3)
    ax.plot([x_left, x_right], [loa_lo, loa_lo], color=palette[1], lw=preset.data_lw, linestyle="--", zorder=3)

    pt_size = float(st.get("point_size", preset.marker_size))
    ax.scatter(means, diffs, s=pt_size * 0.85, color=palette[0], edgecolor="#ffffff", linewidth=0.7, alpha=0.88, zorder=4)

    tx = x_right + 0.025 * m_span
    for yv, txt, col_c in (
        (loa_hi, f"+1.96 SD\n{_fmt_num(loa_hi)}", palette[1]),
        (bias, f"Bias\n{_fmt_num(bias)}", palette[0]),
        (loa_lo, f"−1.96 SD\n{_fmt_num(loa_lo)}", palette[1]),
    ):
        t_obj = ax.text(tx, yv, txt, ha="left", va="center", fontsize=preset.annot_pt, color=col_c, fontweight="bold", zorder=5)
        if preset.text_halo:
            t_obj.set_path_effects([patheffects.withStroke(linewidth=2.0, foreground="#ffffff")])

    ax.set_xlim(x_left, x_plot_right)
    # Keep X ticks strictly under the data cloud, never under the right-hand LoA readout margin
    raw_xt = MaxNLocator(nbins=max(3, preset.max_ticks - 1)).tick_values(x_left, m_max)
    data_xt = [t for t in raw_xt if (x_left - 1e-9) <= t <= (m_max + 0.04 * m_span)]
    if len(data_xt) >= 2:
        ax.set_xticks(data_xt)
    all_y = np.concatenate([diffs, np.array([loa_lo - t_crit * se_loa, loa_hi + t_crit * se_loa, 0.0])])
    y_lo, y_hi = float(np.min(all_y)), float(np.max(all_y))
    ysp = max(y_hi - y_lo, 1e-9)
    ax.set_ylim(y_lo - 0.10 * ysp, y_hi + 0.10 * ysp)

    unit_s = f" ({y_unit})" if y_unit else ""
    ax.set_xlabel(xlabel_ov or f"Mean of {a_name} & {b_name}{unit_s}", fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
    if ylabel_ov:
        ylab = ylabel_ov
    elif ba_percent:
        ylab = f"Difference ({b_name} − {a_name}, %)"
    else:
        ylab = f"Difference ({b_name} − {a_name}){unit_s}"
    ax.set_ylabel(_sanitize_arial_text(ylab) if is_journal else ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
    ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)

    report.metadata.update({
        "method_a": a_name,
        "method_b": b_name,
        "n_pairs": int(n),
        "n_obs": int(n),
        "bias": round(bias, 6),
        "sd_diff": round(sd_d, 6),
        "loa_low": round(loa_lo, 6),
        "loa_high": round(loa_hi, 6),
        "ba_percent": ba_percent,
    })
    return True


def _render_poincare(
    ax: Any,
    df: pd.DataFrame,
    cols: list[ColumnMeta],
    st: dict[str, Any],
    preset: PlotPreset,
    palette: list[str],
    ink_dark: str,
    report: PlotReport,
    *,
    is_journal: bool,
    show_title: bool,
    safe_title: str,
    x_ov: str,
    ycol: str,
    gcol: str | None,
    xlabel_ov: str,
    ylabel_ov: str,
    y_unit: str,
) -> tuple[bool, bool, dict[str, Any], list[Line2D] | None]:
    """Render beat-to-beat Poincaré plot (Y_n vs Y_{n+1}) with SD1/SD2 ellipse (respects NaN gaps)."""
    from matplotlib.patches import Ellipse

    xcol = _resolve_x_col(df, cols, ycol, x_ov) if (x_ov or any(c.role == ColumnRole.TIME_OR_DOSE for c in cols)) else None
    series_names = list(dict.fromkeys(df[gcol].dropna().astype(str).tolist())) if (gcol and gcol in df.columns and df[gcol].notna().any()) else ["Series"]
    all_pts: list[float] = []
    stats_by_series: dict[str, dict[str, float]] = {}
    legend_handles: list[Line2D] = []
    pt_size = float(st.get("point_size", preset.marker_size))
    ellipse_k = 1.96 if bool(st.get("poincare_ci95", False)) else 1.0
    total_pairs = 0
    total_gaps_skipped = 0

    for gi, sname in enumerate(series_names):
        sub = df[df[gcol].astype(str) == sname].copy() if (gcol and gcol in df.columns and len(series_names) >= 2) else df.copy()
        if xcol and xcol in sub.columns:
            sub["_ord"] = pd.to_numeric(sub[xcol], errors="coerce")
            sub = sub.sort_values("_ord", kind="mergesort")
        y_seq = pd.to_numeric(sub[ycol], errors="coerce").to_numpy(dtype=float)
        # Strictly build consecutive pairs WITHOUT dropping NaNs first!
        x_n: list[float] = []
        y_n1: list[float] = []
        for k in range(len(y_seq) - 1):
            a, b = y_seq[k], y_seq[k + 1]
            if math.isfinite(a) and math.isfinite(b):
                x_n.append(float(a))
                y_n1.append(float(b))
            else:
                total_gaps_skipped += 1
        if len(x_n) < 4:
            continue
        xa = np.asarray(x_n, dtype=float)
        ya = np.asarray(y_n1, dtype=float)
        col_c = palette[gi % len(palette)]
        mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
        if bool(st.get("poincare_connect", False)):
            ax.plot(xa, ya, color=col_c, lw=max(0.55, preset.pair_lw * 0.65), alpha=0.35, zorder=2)
        ax.scatter(xa, ya, s=pt_size * 0.78, marker=mk, color=col_c, edgecolor="#ffffff", linewidth=0.55, alpha=0.82, zorder=3)

        diffs = ya - xa
        sums = ya + xa
        sd1 = float(np.std(diffs, ddof=1) / math.sqrt(2.0))
        sd2 = float(np.std(sums, ddof=1) / math.sqrt(2.0))
        ratio = float(sd1 / sd2) if sd2 > 0 else 0.0
        mu = float(np.mean(np.concatenate([xa, ya])))
        ell = Ellipse(
            (mu, mu),
            width=max(2.0 * sd2 * ellipse_k, 1e-9),
            height=max(2.0 * sd1 * ellipse_k, 1e-9),
            angle=45.0,
            facecolor=to_rgba(col_c, 0.14),
            edgecolor=col_c,
            linewidth=preset.data_lw,
            zorder=4,
        )
        ax.add_patch(ell)
        if len(series_names) == 1:
            d1 = sd1 * ellipse_k / math.sqrt(2.0)
            d2 = sd2 * ellipse_k / math.sqrt(2.0)
            ax.plot([mu, mu + d2], [mu, mu + d2], color=ink_dark, lw=preset.err_lw, linestyle="-", zorder=5)
            ax.plot([mu, mu - d1], [mu, mu + d1], color=palette[1], lw=preset.err_lw, linestyle="-", zorder=5)
        all_pts.extend(xa.tolist())
        all_pts.extend(ya.tolist())
        stats_by_series[sname] = {
            "n_pairs": len(xa),
            "sd1": round(sd1, 5),
            "sd2": round(sd2, 5),
            "sd1_sd2_ratio": round(ratio, 4),
            "mean": round(mu, 5),
        }
        total_pairs += len(xa)
        legend_handles.append(Line2D([], [], marker=mk, ls="-", color=col_c, lw=preset.data_lw, markersize=round(max(4.5, math.sqrt(pt_size) * 0.72), 2), label=f"{sname} (SD1={_fmt_num(sd1)}, SD2={_fmt_num(sd2)})"))

    if total_pairs < 4:
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        _draw_notice(ax, "Poincaré plot requires ≥ 4 valid consecutive beats\n(NaN gaps are never bridged).", preset, is_error=True)
        report.block("Poincaré plot requires at least 4 valid consecutive pairs.")
        return True, False, {}, None

    p_lo, p_hi = float(np.min(all_pts)), float(np.max(all_pts))
    pad = max((p_hi - p_lo) * 0.12, 1e-6)
    lo, hi = p_lo - pad, p_hi + pad
    ax.plot([lo, hi], [lo, hi], color="#94a3b8", lw=max(0.65, preset.spine_lw * 0.8), linestyle=":", zorder=1)
    ax.set_xlim(lo, hi)
    ax.set_ylim(lo, hi)
    ax.set_aspect("equal", adjustable="box")

    u_str = f" ({y_unit})" if y_unit else ""
    var_lbl = ycol.strip()
    if y_unit and var_lbl.lower().endswith(f"_{y_unit.lower()}"):
        var_lbl = var_lbl[: -(len(y_unit) + 1)]
    var_lbl = var_lbl.replace("_", " ")
    xlab = xlabel_ov or f"{var_lbl}$_n${u_str}"
    ylab = ylabel_ov or f"{var_lbl}$_{{n+1}}${u_str}"
    ax.set_xlabel(_sanitize_arial_text(xlab) if is_journal else xlab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
    ax.set_ylabel(_sanitize_arial_text(ylab) if is_journal else ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
    ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)

    first_st = next(iter(stats_by_series.values()))
    if len(stats_by_series) == 1:
        t_box = ax.text(
            0.04, 0.94,
            f"SD1 = {_fmt_num(first_st['sd1'])}\nSD2 = {_fmt_num(first_st['sd2'])}\nSD1/SD2 = {first_st['sd1_sd2_ratio']:.2f}",
            transform=ax.transAxes, va="top", ha="left", fontsize=preset.annot_pt, color=ink_dark,
            bbox={"boxstyle": "round,pad=0.25", "facecolor": "#ffffff", "edgecolor": "#cbd5e1", "linewidth": max(0.5, preset.spine_lw * 0.7), "alpha": 0.92},
            zorder=6,
        )
    report.metadata.update({
        "n_pairs": total_pairs,
        "n_obs": total_pairs,
        "n_gaps_skipped": total_gaps_skipped,
        "sd1": first_st["sd1"],
        "sd2": first_st["sd2"],
        "sd1_sd2_ratio": first_st["sd1_sd2_ratio"],
        "poincare_by_series": stats_by_series,
    })
    leg_kw = {"frameon": False, "fontsize": preset.legend_pt, "loc": "lower right", "borderaxespad": 0.45 if preset.box_spines else 0.25}
    return True, (len(stats_by_series) >= 2), leg_kw, (legend_handles if len(stats_by_series) >= 2 else None)


def _render_restitution(
    ax: Any,
    df: pd.DataFrame,
    cols: list[ColumnMeta],
    st: dict[str, Any],
    preset: PlotPreset,
    palette: list[str],
    ink_dark: str,
    report: PlotReport,
    calc_err: Any,
    err_short: str,
    verified_fit: dict[str, Any] | None,
    *,
    is_journal: bool,
    show_title: bool,
    safe_title: str,
    x_ov: str,
    ycol: str,
    gcol: str | None,
    scol: str | None,
    xlabel_ov: str,
    ylabel_ov: str,
    x_unit: str,
    y_unit: str,
    show_legend_req: bool,
) -> tuple[bool, bool, dict[str, Any], list[Line2D] | None]:
    """Render cardiac restitution / frequency-dependence curve (DI/BCL/Hz vs APD80/CaTD80/Tau)."""
    xcol = _resolve_x_col(df, cols, ycol, x_ov)
    if not xcol:
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        _draw_notice(ax, "Restitution curve requires a numeric DI / BCL / Hz X column.", preset, is_error=True)
        report.block("Missing numeric X column for restitution curve.")
        return True, False, {}, None

    work = df.copy()
    work["_x"] = pd.to_numeric(work[xcol], errors="coerce")
    work["_y"] = pd.to_numeric(work[ycol], errors="coerce")
    work = work.dropna(subset=["_x", "_y"]).copy()
    if work.empty:
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
        _draw_notice(ax, "No numeric (X, Y) pairs for restitution curve.", preset, is_error=True)
        report.block("No valid numeric pairs for restitution curve.")
        return True, False, {}, None

    series_names = list(dict.fromkeys(work[gcol].dropna().astype(str).tolist())) if (gcol and gcol in work.columns and work[gcol].notna().any()) else ["Curve"]
    has_units = bool(scol and scol in work.columns and work[scol].dropna().nunique() >= 2)
    pt_size = float(st.get("point_size", preset.marker_size))
    legend_handles: list[Line2D] = []
    max_slopes: dict[str, float] = {}
    steepest_anchor: tuple[float, float] | None = None
    best_slope = -1.0

    for gi, sname in enumerate(series_names):
        sub = work[work[gcol].astype(str) == sname] if (gcol and gcol in work.columns and len(series_names) >= 2) else work
        if sub.empty:
            continue
        col_c = palette[gi % len(palette)]
        mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
        ls = LINESTYLE_CYCLE[gi % len(LINESTYLE_CYCLE)] if preset.bw_linestyles else "-"

        xs_u: list[float] = []
        ms_u: list[float] = []
        es_u: list[float] = []
        for xv, xgrp in sub.groupby("_x", sort=True):
            if has_units and scol:
                arr = xgrp.groupby(scol)["_y"].mean().to_numpy(dtype=float)
            else:
                arr = xgrp["_y"].to_numpy(dtype=float)
            arr = arr[np.isfinite(arr)]
            if len(arr) == 0:
                continue
            xs_u.append(float(xv))
            ms_u.append(float(np.mean(arr)))
            es_u.append(float(calc_err(arr)))
        xa = np.asarray(xs_u, dtype=float)
        ma = np.asarray(ms_u, dtype=float)
        ea = np.asarray(es_u, dtype=float)
        if len(xa) == 0:
            continue
        ax.errorbar(
            xa, ma, yerr=ea if np.any(ea > 0) else None,
            color=col_c, linestyle=ls, lw=preset.data_lw,
            marker=mk, markersize=round(max(4.4, math.sqrt(pt_size) * 0.80), 2),
            markerfacecolor=col_c, markeredgecolor="#ffffff", markeredgewidth=0.65,
            elinewidth=preset.err_lw, capsize=preset.capsize, capthick=preset.err_lw,
            zorder=4,
        )
        if len(xa) >= 2:
            dxs = np.diff(xa)
            dys = np.diff(ma)
            slopes = np.abs(dys / np.where(np.abs(dxs) > 1e-12, dxs, np.nan))
            fin_sl = np.where(np.isfinite(slopes))[0]
            if len(fin_sl) > 0:
                idx_m = int(fin_sl[int(np.argmax(slopes[fin_sl]))])
                m_sl = float(slopes[idx_m])
                max_slopes[sname] = round(m_sl, 4)
                if m_sl > best_slope:
                    best_slope = m_sl
                    steepest_anchor = (float(xa[idx_m]), float(ma[idx_m]))
        legend_handles.append(Line2D([], [], color=col_c, linestyle=ls, lw=preset.data_lw, marker=mk, markerfacecolor=col_c, markeredgecolor="#ffffff", markersize=round(max(4.4, math.sqrt(pt_size) * 0.80), 2), label=sname))

    # Optional verified fit overlay (zero silent fitting!)
    fit_mode = str(st.get("fit_mode", "none") or "none")
    if fit_mode != "none" and verified_fit is not None:
        all_x = work["_x"].to_numpy(dtype=float)
        fit_err, xg, yg, c_lo, c_hi, fit_cap = _evaluate_fit_model(fit_mode, verified_fit, all_x, compact=False)
        if fit_err is None and xg is not None and yg is not None:
            if c_lo is not None and c_hi is not None and np.all(np.isfinite(c_lo)) and np.all(np.isfinite(c_hi)):
                ax.fill_between(xg, c_lo, c_hi, color=ink_dark, alpha=0.10, lw=0, zorder=2)
            ax.plot(xg, yg, color=ink_dark, lw=preset.fit_lw, linestyle="-", zorder=3)
            report.metadata["fit_caption"] = fit_cap

    if bool(st.get("restitution_show_slope1", False)) and steepest_anchor is not None:
        x_lo, x_hi = float(work["_x"].min()), float(work["_x"].max())
        x_span = max(x_hi - x_lo, 1e-9)
        ax_x, ax_y = steepest_anchor
        seg = 0.28 * x_span
        tx = np.array([max(x_lo, ax_x - 0.1 * seg), min(x_hi, ax_x + seg)])
        ty = ax_y + 1.0 * (tx - ax_x)
        ax.plot(tx, ty, color=ink_dark, lw=max(0.85, preset.spine_lw), linestyle="--", zorder=5)
        st_lbl = ax.text(tx[-1], ty[-1], "Slope = 1", ha="left", va="bottom", fontsize=preset.annot_pt, color=ink_dark, fontweight="bold", zorder=6)
        if preset.text_halo:
            st_lbl.set_path_effects([patheffects.withStroke(linewidth=2.0, foreground="#ffffff")])
        report.metadata["slope1_reference"] = True

    xlab = _format_axis_label(xcol, xlabel_ov, x_unit, ptype="xy_line", sanitize_arial=is_journal)
    ylab = _format_axis_label(ycol, ylabel_ov, y_unit, ptype="xy_line", sanitize_arial=is_journal)
    ax.set_xlabel(xlab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
    ax.set_ylabel(ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
    ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)

    report.metadata.update({
        "n_obs": int(len(work)),
        "n_series": len(series_names),
        "n_units": int(work[scol].nunique()) if (has_units and scol) else None,
        "max_slope_by_series": max_slopes,
        "max_slope": max(max_slopes.values()) if max_slopes else None,
        "error_mode": err_short,
    })
    leg_kw = {"frameon": False, "fontsize": preset.legend_pt, "loc": "lower right", "borderaxespad": 0.55 if preset.box_spines else 0.25}
    return True, bool(show_legend_req or len(series_names) >= 2), leg_kw, (legend_handles if legend_handles else None)


# ── Per-element overrides & X/Y axis limit helpers (v1.0) ───────────────────

def _parse_opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fv = float(val)
        return fv if math.isfinite(fv) else None
    s = str(val).strip()
    if not s:
        return None
    try:
        fv = float(s)
        return fv if math.isfinite(fv) else None
    except ValueError:
        return None


def _apply_element_overrides(preset: PlotPreset, style: dict[str, Any]) -> PlotPreset:
    """Apply explicit per-element typography, stroke, tick, and frame overrides onto a PlotPreset."""
    if not style:
        return preset
    updates: dict[str, Any] = {}
    for fk in ("title_pt", "label_pt", "tick_pt", "legend_pt"):
        fv = _parse_opt_float(style.get(fk))
        if fv is not None and fv > 0:
            updates[fk] = max(5.0, min(36.0, fv))
    for lk in ("spine_lw", "data_lw", "err_lw"):
        lv = _parse_opt_float(style.get(lk))
        if lv is not None and lv > 0:
            updates[lk] = max(0.35, min(6.0, lv))
    if "spine_lw" in updates:
        updates["tick_lw"] = max(0.5, updates["spine_lw"] * 0.9)
    td = str(style.get("tick_dir", "") or "").strip().lower()
    if td in ("out", "in"):
        updates["tick_dir"] = td
    bs = style.get("box_spines")
    if isinstance(bs, bool):
        updates["box_spines"] = bs
    elif isinstance(bs, str) and bs.strip().lower() in ("true", "false"):
        updates["box_spines"] = bs.strip().lower() == "true"
    return replace(preset, **updates) if updates else preset


def _apply_axis_limits_and_ticks(
    ax: Any,
    *,
    is_numeric_x: bool,
    log_x: bool,
    log_y: bool,
    xmin_ov: Any,
    xmax_ov: Any,
    ymin_ov: Any,
    ymax_ov: Any,
    x_step: Any,
    y_step: Any,
    report: PlotReport,
) -> tuple[bool, bool]:
    """Apply optional explicit X/Y axis limits and major tick step locators safely."""
    custom_x = False
    custom_y = False

    if is_numeric_x:
        xlo_ov = _parse_opt_float(xmin_ov)
        xhi_ov = _parse_opt_float(xmax_ov)
        cur_xlo, cur_xhi = ax.get_xlim()
        if xlo_ov is not None or xhi_ov is not None:
            lo = xlo_ov if xlo_ov is not None else cur_xlo
            hi = xhi_ov if xhi_ov is not None else cur_xhi
            if log_x:
                if lo <= 0:
                    report.warn("Log X min must be > 0; kept automatic lower limit.")
                    lo = cur_xlo
                if hi <= 0:
                    report.warn("Log X max must be > 0; kept automatic upper limit.")
                    hi = cur_xhi
            if lo > hi:
                lo, hi = hi, lo
            if lo < hi:
                ax.set_xlim(lo, hi)
                cur_xlo, cur_xhi = lo, hi
        xs = _parse_opt_float(x_step)
        if xs is not None and xs > 0 and not log_x:
            span_x = abs(float(cur_xhi) - float(cur_xlo))
            if span_x / xs <= 40.0:
                ax.xaxis.set_major_locator(MultipleLocator(xs))
                custom_x = True
            else:
                report.warn("X tick step too small for axis span; ignored.")

    ylo_ov = _parse_opt_float(ymin_ov)
    yhi_ov = _parse_opt_float(ymax_ov)
    cur_ylo, cur_yhi = ax.get_ylim()
    if ylo_ov is not None or yhi_ov is not None:
        lo = ylo_ov if ylo_ov is not None else cur_ylo
        hi = yhi_ov if yhi_ov is not None else cur_yhi
        if log_y:
            if lo <= 0:
                report.warn("Log Y min must be > 0; kept automatic lower limit.")
                lo = cur_ylo
            if hi <= 0:
                report.warn("Log Y max must be > 0; kept automatic upper limit.")
                hi = cur_yhi
        if lo > hi:
            lo, hi = hi, lo
        if lo < hi:
            ax.set_ylim(lo, hi)
            cur_ylo, cur_yhi = lo, hi
    ys = _parse_opt_float(y_step)
    if ys is not None and ys > 0 and not log_y:
        span_y = abs(float(cur_yhi) - float(cur_ylo))
        if span_y / ys <= 40.0:
            ax.yaxis.set_major_locator(MultipleLocator(ys))
            custom_y = True
        else:
            report.warn("Y tick step too small for axis span; ignored.")

    return custom_x, custom_y


def _apply_legend_loc_override(legend_kwargs: dict[str, Any], style: dict[str, Any]) -> None:
    """Apply optional explicit legend location override."""
    loc = str(style.get("legend_loc", "") or "").strip().lower()
    if not loc or loc == "auto":
        return
    if loc in ("best", "upper right", "upper left", "lower right", "lower left"):
        legend_kwargs["loc"] = loc
        legend_kwargs.pop("bbox_to_anchor", None)
    elif loc == "top":
        legend_kwargs["loc"] = "lower center"
        legend_kwargs["bbox_to_anchor"] = (0.5, 1.02)
    elif loc == "right":
        legend_kwargs["loc"] = "center left"
        legend_kwargs["bbox_to_anchor"] = (1.02, 0.5)


# ── Main publication renderer ────────────────────────────────────────────────

def render_plot_to_axes(
    ax: Any,
    title: str,
    cols: list[ColumnMeta],
    rows: list[list[Any]],
    ptype: str = "grouped_scatter",
    style: dict[str, Any] | None = None,
    verified_fit: dict[str, Any] | None = None,
    stat_brackets: list[dict[str, Any]] | None = None,
) -> PlotReport:
    """Render one of the 7 publication plot types onto `ax` and return a `PlotReport`."""
    st = style or {}
    preset = _apply_element_overrides(_resolve_preset(st), st)
    report = PlotReport(metadata={"plot_type": ptype, "preset": preset.key})

    proof_mode = str(st.get("proofing", "none") or "none").strip().lower()
    raw_palette = list(st.get("palette") or DEFAULT_PALETTE)
    palette = [apply_proofing_color(c, proof_mode) for c in raw_palette]
    ink_dark = apply_proofing_color(INK_DARK, proof_mode)

    error_mode = str(st.get("error_bars", "sd") or "sd")
    user_marker = str(st.get("marker", "o") or "o")
    base_pt_size = float(st.get("point_size", preset.marker_size))
    # In compact/journal mode cap oversized user defaults while allowing smaller adjustments
    is_journal = preset.key in JOURNAL_PRESET_KEYS
    is_compact = preset.key in (JOURNAL_PRESET_KEYS | {"compact_85mm"})
    safe_title = _sanitize_arial_text(title) if is_journal else _sanitize_arial_superscripts(title)
    point_size = min(base_pt_size, 32.0) if (preset.key == "compact_85mm" and base_pt_size == 42.0) else base_pt_size
    if is_compact and "point_size" not in st:
        point_size = preset.marker_size
    alpha = float(st.get("alpha", 0.88))
    show_legend_req = bool(st.get("show_legend", False))
    show_legend = show_legend_req
    show_title = bool(st.get("show_title", True))
    connect_units = bool(st.get("connect_units", False))
    custom_yticks_set = False
    brackets_drawn = False
    log_x = bool(st.get("log_x", False))
    log_y = bool(st.get("log_y", False))
    fit_mode = str(st.get("fit_mode", "none") or "none")
    xlabel_ov = str(st.get("xlabel", "") or "").strip()
    ylabel_ov = str(st.get("ylabel", "") or "").strip()
    x_unit = str(st.get("x_unit", "") or "").strip()
    y_unit = str(st.get("y_unit", "") or "").strip()
    xmin_ov = st.get("xmin")
    xmax_ov = st.get("xmax")
    x_step_ov = st.get("x_tick_step")
    ymin_ov = st.get("ymin")
    ymax_ov = st.get("ymax")
    y_step_ov = st.get("y_tick_step")
    x_ov = str(st.get("x_col", "") or "").strip()
    y_ov = str(st.get("y_col", "") or "").strip()
    g_ov = str(st.get("group_col", "") or "").strip()
    u_ov = str(st.get("unit_col", "") or "").strip()
    show_grid = bool(st["show_grid"]) if "show_grid" in st else preset.default_grid

    ax.set_facecolor("#ffffff")
    if not cols or not rows:
        _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
        ax.set_title(title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
        _draw_notice(ax, "No data to plot", preset, is_error=True)
        report.block("No data to plot.")
        return report

    df = pd.DataFrame(rows, columns=[c.name for c in cols])
    val_cols = [c.name for c in cols if c.role == ColumnRole.VALUE]
    grp_cols = [c.name for c in cols if c.role in (ColumnRole.GROUP, ColumnRole.FACTOR)]
    subj_cols = [c.name for c in cols if c.role == ColumnRole.SUBJECT]
    subunit_cols = [c.name for c in cols if c.role == ColumnRole.SUBUNIT]

    ycol = y_ov if (y_ov and y_ov in df.columns) else (val_cols[0] if val_cols else cols[-1].name)
    gcol = g_ov if (g_ov and g_ov in df.columns) else (grp_cols[0] if grp_cols else None)
    scol = u_ov if (u_ov and u_ov in df.columns) else (subj_cols[0] if subj_cols else None)

    err_short = {"sd": "SD", "sem": "SEM", "ci95": "95% CI", "iqr": "IQR", "none": "mean"}.get(error_mode, error_mode)

    def calc_err(arr: np.ndarray) -> float:
        if len(arr) < 2 or error_mode == "none":
            return 0.0
        if error_mode == "iqr":
            return float(np.percentile(arr, 75) - np.percentile(arr, 25)) * 0.5
        sd = float(np.std(arr, ddof=1))
        if error_mode == "sd":
            return sd
        sem = sd / math.sqrt(len(arr))
        if error_mode == "sem":
            return float(sem)
        t_crit = float(stats.t.ppf(0.975, df=len(arr) - 1))
        return float(t_crit * sem)

    footnotes: list[str] = []
    is_numeric_x = ptype in ("xy", "xy_line", "kinetic_trace", "bland_altman", "poincare", "restitution")
    apply_chrome_at_end = True
    legend_kwargs: dict[str, Any] = {
        "frameon": False,
        "fontsize": preset.legend_pt,
        "handletextpad": 0.4,
        "columnspacing": 0.8,
        "borderaxespad": 0.55 if preset.box_spines else 0.3,
    }
    custom_legend_handles: list[Line2D] | None = None

    # ── S10.6 Cardiac Physiology Toolkit dispatch ─────────────────────────
    if ptype == "kinetic_trace":
        _handled, show_legend, leg_kw_c, handles_c, footnotes, apply_chrome_at_end = _render_kinetic_trace(
            ax, title, df, cols, st, preset, palette, ink_dark, report, calc_err, err_short,
            is_journal=is_journal, show_title=show_title, safe_title=safe_title,
            x_ov=x_ov, ycol=ycol, gcol=gcol, scol=scol,
            xlabel_ov=xlabel_ov, ylabel_ov=ylabel_ov, x_unit=x_unit, y_unit=y_unit,
            show_legend_req=show_legend_req, alpha=alpha,
        )
        if not report.is_exportable:
            return report
        if handles_c:
            custom_legend_handles = handles_c
        legend_kwargs.update(leg_kw_c)
        _apply_legend_loc_override(legend_kwargs, st)
        if log_x:
            ax.set_xscale("log")
        if log_y:
            ax.set_yscale("log")
        cx, cy = _apply_axis_limits_and_ticks(
            ax, is_numeric_x=True, log_x=log_x, log_y=log_y,
            xmin_ov=xmin_ov, xmax_ov=xmax_ov, ymin_ov=ymin_ov, ymax_ov=ymax_ov,
            x_step=x_step_ov, y_step=y_step_ov, report=report,
        )
        if show_legend and custom_legend_handles:
            ax.legend(handles=custom_legend_handles, **legend_kwargs)
        if apply_chrome_at_end:
            _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=log_x, log_y=log_y, show_grid=show_grid, keep_custom_yticks=cy, keep_custom_xticks=cx)
        return report

    if ptype == "spark_rate":
        _handled, show_legend, leg_kw_c, handles_c, _ = _render_spark_rate(
            ax, df, cols, st, preset, palette, ink_dark, report, calc_err, err_short, stat_brackets,
            is_journal=is_journal, show_title=show_title, safe_title=safe_title,
            ycol=ycol, gcol=gcol, scol=scol,
            xlabel_ov=xlabel_ov, ylabel_ov=ylabel_ov, y_unit=y_unit, proof_mode=proof_mode,
        )
        if not report.is_exportable:
            return report
        if handles_c:
            custom_legend_handles = handles_c
        legend_kwargs.update(leg_kw_c)
        _apply_legend_loc_override(legend_kwargs, st)
        if show_legend and custom_legend_handles:
            ax.legend(handles=custom_legend_handles, **legend_kwargs)
        if log_y:
            ax.set_yscale("log")
        _cx, cy = _apply_axis_limits_and_ticks(
            ax, is_numeric_x=False, log_x=False, log_y=log_y,
            xmin_ov=None, xmax_ov=None, ymin_ov=ymin_ov, ymax_ov=ymax_ov,
            x_step=None, y_step=y_step_ov, report=report,
        )
        _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=log_y, show_grid=show_grid, keep_custom_yticks=cy)
        return report

    if ptype == "bland_altman":
        _render_bland_altman(
            ax, df, cols, st, preset, palette, ink_dark, report,
            is_journal=is_journal, show_title=show_title, safe_title=safe_title,
            x_ov=x_ov, y_ov=y_ov, gcol=gcol, scol=scol,
            xlabel_ov=xlabel_ov, ylabel_ov=ylabel_ov, y_unit=y_unit,
        )
        if not report.is_exportable:
            return report
        cx, cy = _apply_axis_limits_and_ticks(
            ax, is_numeric_x=True, log_x=False, log_y=False,
            xmin_ov=xmin_ov, xmax_ov=xmax_ov, ymin_ov=ymin_ov, ymax_ov=ymax_ov,
            x_step=x_step_ov, y_step=y_step_ov, report=report,
        )
        keep_cx = True if (cx or (_parse_opt_float(xmin_ov) is None and _parse_opt_float(xmax_ov) is None)) else False
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=show_grid, keep_custom_yticks=cy, keep_custom_xticks=keep_cx)
        return report

    if ptype == "poincare":
        _handled, show_legend, leg_kw_c, handles_c = _render_poincare(
            ax, df, cols, st, preset, palette, ink_dark, report,
            is_journal=is_journal, show_title=show_title, safe_title=safe_title,
            x_ov=x_ov, ycol=ycol, gcol=gcol,
            xlabel_ov=xlabel_ov, ylabel_ov=ylabel_ov, y_unit=y_unit,
        )
        if not report.is_exportable:
            return report
        _apply_legend_loc_override(leg_kw_c, st)
        if show_legend and handles_c:
            ax.legend(handles=handles_c, **leg_kw_c)
        cx, cy = _apply_axis_limits_and_ticks(
            ax, is_numeric_x=True, log_x=False, log_y=False,
            xmin_ov=xmin_ov, xmax_ov=xmax_ov, ymin_ov=ymin_ov, ymax_ov=ymax_ov,
            x_step=x_step_ov, y_step=y_step_ov, report=report,
        )
        keep_cy = True if (cy or (_parse_opt_float(ymin_ov) is None and _parse_opt_float(ymax_ov) is None)) else False
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=show_grid, keep_custom_yticks=keep_cy, keep_custom_xticks=cx)
        return report

    if ptype == "restitution":
        _handled, show_legend, leg_kw_c, handles_c = _render_restitution(
            ax, df, cols, st, preset, palette, ink_dark, report, calc_err, err_short, verified_fit,
            is_journal=is_journal, show_title=show_title, safe_title=safe_title,
            x_ov=x_ov, ycol=ycol, gcol=gcol, scol=scol,
            xlabel_ov=xlabel_ov, ylabel_ov=ylabel_ov, x_unit=x_unit, y_unit=y_unit,
            show_legend_req=show_legend_req,
        )
        if not report.is_exportable:
            return report
        _apply_legend_loc_override(leg_kw_c, st)
        if show_legend and handles_c:
            ax.legend(handles=handles_c, **leg_kw_c)
        if log_x:
            ax.set_xscale("log")
        if log_y:
            ax.set_yscale("log")
        cx, cy = _apply_axis_limits_and_ticks(
            ax, is_numeric_x=True, log_x=log_x, log_y=log_y,
            xmin_ov=xmin_ov, xmax_ov=xmax_ov, ymin_ov=ymin_ov, ymax_ov=ymax_ov,
            x_step=x_step_ov, y_step=y_step_ov, report=report,
        )
        _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=log_x, log_y=log_y, show_grid=show_grid, keep_custom_yticks=cy, keep_custom_xticks=cx)
        return report

    # ── XY scatter / Dose-response & XY Line + Points (Traces) ────────────
    if ptype in ("xy", "xy_line"):
        xcol = _resolve_x_col(df, cols, ycol, x_ov)
        if not xcol:
            _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
            ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=5)
            _draw_notice(
                ax,
                "XY plot requires a numeric X column.\nChoose 'X column' or assign X / Time / Dose role.",
                preset,
                is_error=True,
            )
            report.block("Missing numeric X column for XY plot.")
            return report

        if xcol == ycol:
            _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
            ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=5)
            _draw_notice(
                ax,
                f"X and Y both point to '{xcol}'.\nSelect distinct numeric X and Y columns.",
                preset,
                is_error=True,
            )
            report.block(f"Invalid XY mapping: X and Y are both '{xcol}'.")
            return report

        work = df.copy()
        work["_x"] = pd.to_numeric(work[xcol], errors="coerce")
        work["_y"] = pd.to_numeric(work[ycol], errors="coerce")
        # For traces keep rows with valid X and NaN Y so missing values break the line!
        if ptype == "xy_line":
            work = work.dropna(subset=["_x"]).copy()
            valid_pairs = work.dropna(subset=["_y"])
        else:
            work = work.dropna(subset=["_x", "_y"]).copy()
            valid_pairs = work

        if valid_pairs.empty:
            _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
            ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=5)
            _draw_notice(ax, f"No numeric (X={xcol}, Y={ycol}) pairs to plot.", preset, is_error=True)
            report.block(f"No valid numeric (X={xcol}, Y={ycol}) pairs.")
            return report

        # Safe log_x handling
        if log_x:
            non_pos = int((work["_x"] <= 0).sum())
            if non_pos > 0:
                work = work[work["_x"] > 0].copy()
                valid_pairs = work.dropna(subset=["_y"])
                if valid_pairs.empty:
                    _apply_axis_chrome(ax, preset, is_numeric_x=True, log_x=False, log_y=False, show_grid=False)
                    ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=5)
                    _draw_notice(ax, "Log X axis requires strictly positive X values.", preset, is_error=True)
                    report.block("Log X requested, but no strictly positive X values remain.")
                    return report
                report.warn(f"Log X omitted {non_pos} row(s) with X ≤ 0.")
                footnotes.append(f"Log X: {non_pos} X≤0 omitted")

        all_x = valid_pairs["_x"].to_numpy(dtype=float)
        if gcol and gcol in work.columns and work[gcol].notna().any():
            series_names = list(dict.fromkeys(work[gcol].dropna().astype(str).tolist()))
        else:
            series_names = []

        if ptype == "xy_line":
            total_gaps = 0
            end_points: list[tuple[float, float, str, str]] = []
            series_list = [(sname, work[work[gcol].astype(str) == sname]) for sname in series_names] if len(series_names) >= 2 else [(series_names[0] if series_names else "Trace", work)]
            for gi, (sname, sub) in enumerate(series_list):
                if sub.empty:
                    continue
                sub = sub.sort_values("_x", kind="mergesort")
                xv = sub["_x"].to_numpy(dtype=float)
                yv = sub["_y"].to_numpy(dtype=float)
                valid_mask = np.isfinite(yv)
                if not valid_mask.any():
                    continue
                # Count internal missing-value gaps
                v_idx = np.flatnonzero(valid_mask)
                n_gaps = int(np.sum(np.diff(v_idx) > 1)) if len(v_idx) > 1 else 0
                total_gaps += n_gaps
                mk_idx = _compute_markevery(yv, preset.target_trace_markers)
                col_c = palette[gi % len(palette)]
                mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)] if len(series_list) >= 2 else user_marker
                ls = LINESTYLE_CYCLE[gi % len(LINESTYLE_CYCLE)]
                ax.plot(
                    xv,
                    yv,
                    color=col_c,
                    linestyle=ls,
                    linewidth=max(0.75, preset.data_lw),
                    marker=mk,
                    markersize=max(3.2, math.sqrt(point_size) * 0.72),
                    markerfacecolor=col_c,
                    markeredgecolor="#ffffff",
                    markeredgewidth=0.5,
                    markevery=mk_idx,
                    alpha=min(alpha + 0.05, 0.96),
                    label=sname,
                    zorder=3,
                )
                last_i = int(v_idx[-1])
                end_points.append((float(xv[last_i]), float(yv[last_i]), sname, col_c))

            if total_gaps > 0:
                footnotes.append(f"Gaps shown as breaks ({total_gaps})")
                report.metadata["n_gaps"] = total_gaps

            # Direct end-of-trace labels when 2..4 series are cleanly separated vertically
            use_direct_labels = False
            if 2 <= len(end_points) <= 4 and not show_legend_req:
                ys_all = valid_pairs["_y"].to_numpy(dtype=float)
                y_span = max(float(np.ptp(ys_all)), 1e-9)
                sorted_ends = sorted(e[1] for e in end_points)
                min_gap = min(sorted_ends[i + 1] - sorted_ends[i] for i in range(len(sorted_ends) - 1))
                if min_gap / y_span >= 0.14:
                    use_direct_labels = True
                    x_span = max(float(np.ptp(all_x)), 1e-9)
                    x_lo_lim = float(np.min(all_x))
                    x_hi_lim = float(np.max(all_x))
                    pad_r = x_span * (0.28 if is_compact else 0.20)
                    ax.set_xlim(x_lo_lim - x_span * 0.03, x_hi_lim + pad_r)
                    for ex, ey, sname, col_c in end_points:
                        dlbl = ax.text(
                            ex + x_span * 0.025,
                            ey,
                            sname,
                            fontsize=preset.legend_pt,
                            color=col_c,
                            fontweight="bold",
                            va="center",
                            ha="left",
                            clip_on=False,
                        )
                        if preset.text_halo:
                            dlbl.set_path_effects([patheffects.withStroke(linewidth=2.0, foreground="#ffffff")])
                    show_legend = False
            if len(series_list) >= 2 and not use_direct_labels:
                show_legend = True
                legend_kwargs.update({"loc": "lower center", "bbox_to_anchor": (0.5, 1.01), "ncol": min(len(series_list), 3)})
            report.metadata["n_series"] = len(series_list)
            report.metadata["n_points"] = int(len(valid_pairs))

        else:  # xy scatter / dose-response
            series_list = [(sname, work[work[gcol].astype(str) == sname]) for sname in series_names] if len(series_names) >= 2 else [("Data", work)]
            for gi, (sname, sub) in enumerate(series_list):
                if sub.empty:
                    continue
                col_c = palette[gi % len(palette)]
                mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)] if len(series_list) >= 2 else user_marker
                ax.scatter(
                    sub["_x"].to_numpy(dtype=float),
                    sub["_y"].to_numpy(dtype=float),
                    color=col_c,
                    marker=mk,
                    s=(point_size * 0.78) if is_journal else point_size,
                    alpha=alpha,
                    edgecolor="#ffffff",
                    linewidth=0.65 if is_journal else 0.55,
                    label=sname,
                    zorder=3,
                )
            if len(series_list) >= 2:
                show_legend = True
                legend_kwargs.update({"loc": "lower center", "bbox_to_anchor": (0.5, 1.01), "ncol": min(len(series_list), 3)})
            report.metadata["n_series"] = len(series_list)
            report.metadata["n_points"] = int(len(valid_pairs))

        if log_x:
            ax.set_xscale("log")
            x_fin = all_x[np.isfinite(all_x) & (all_x > 0)]
            if len(x_fin) >= 2 and float(np.max(x_fin)) > float(np.min(x_fin)):
                ax.set_xlim(float(np.min(x_fin)) / 1.45, float(np.max(x_fin)) * 1.45)

        # Verified curve fit overlay (never fits silently!)
        if fit_mode != "none":
            if verified_fit is None:
                _draw_top_badge(
                    ax,
                    "No verified fit run — run Dose–response / Nonlinear regression first",
                    preset,
                    is_error=True,
                )
                report.block("Curve fit requested without a current verified analysis run.")
            else:
                fit_err, xg, yg, ci_lo, ci_hi, fit_caption = _evaluate_fit_model(
                    fit_mode,
                    verified_fit,
                    all_x,
                    compact=is_compact,
                )
                if fit_err is not None:
                    _draw_top_badge(ax, fit_err, preset, is_error=True)
                    report.block(fit_err)
                elif xg is not None and yg is not None:
                    fit_color = palette[1] if len(palette) > 1 else ink_dark
                    if ci_lo is not None and ci_hi is not None and np.all(np.isfinite(ci_lo)) and np.all(np.isfinite(ci_hi)):
                        ax.fill_between(xg, ci_lo, ci_hi, color=fit_color, alpha=0.14, linewidth=0, zorder=2, label="95% CI")
                    else:
                        report.warn("Curve fit CI band unavailable (non-finite covariance or R summary only).")
                    ax.plot(
                        xg,
                        yg,
                        color=fit_color,
                        linewidth=max(0.9, preset.fit_lw),
                        linestyle="-",
                        label=f"Verified {fit_mode}",
                        zorder=4,
                    )
                    footnotes.append(fit_caption)
                    report.metadata["fit_caption"] = fit_caption
                    report.metadata["fit_run_id"] = verified_fit.get("run_id")
                    show_legend = True
                    legend_kwargs.update({"loc": "lower center", "bbox_to_anchor": (0.5, 1.01), "ncol": 3})

        xlab = _format_axis_label(xcol, xlabel_ov, x_unit, ptype=ptype, sanitize_arial=is_journal)
        y_src_col = ycol
        if is_journal and not ylabel_ov and ycol.strip().lower() in {"value", "val", "y", "response", "response_1"}:
            if len(series_names) == 1 and series_names[0] not in ("Data", "Trace", "Value", "Response_1"):
                y_src_col = series_names[0]
            else:
                t_lbl = _clean_title_for_y_label(title)
                if t_lbl:
                    y_src_col = t_lbl
        ylab = _format_axis_label(y_src_col, ylabel_ov, y_unit, ptype=ptype, sanitize_arial=is_journal)
        if is_journal and not show_title:
            _set_axis_label_with_note(ax, xlab, [], preset)
            # Place compact fit summary inside the plot corner (full CI goes to figure caption)
            if report.metadata.get("fit_caption"):
                fc_raw = str(report.metadata["fit_caption"])
                r2_m = re.search(r"R²=[\d.]+", fc_raw)
                p_m = re.search(r"(?:EC50|K|slope)=[^\s(,]+", fc_raw)
                short_parts = [p_m.group(0) if p_m else "", r2_m.group(0) if r2_m else ""]
                short_txt = ", ".join(p for p in short_parts if p)
                if short_txt:
                    ax.text(
                        0.03,
                        0.95,
                        _sanitize_arial_text(short_txt),
                        transform=ax.transAxes,
                        ha="left",
                        va="top",
                        fontsize=preset.annot_pt,
                        color=ink_dark,
                        bbox={"boxstyle": "round,pad=0.22", "facecolor": "#ffffff", "edgecolor": "none", "alpha": 0.80},
                        zorder=6,
                    )
        else:
            _set_axis_label_with_note(ax, xlab, footnotes, preset)
        ax.set_ylabel(ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
        ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=(16 if (show_legend and legend_kwargs.get("loc") == "lower center") else 5) if show_title else 4)
        if is_journal and not log_y and ymin_ov is None and ymax_ov is None and fit_mode == "none":
            nice_xy = _nice_journal_ylim(valid_pairs["_y"].to_numpy(dtype=float))
            if nice_xy is not None:
                lo_t, hi_t, ticks = nice_xy
                ax.set_ylim(lo_t, hi_t)
                ax.set_yticks(ticks)
                custom_yticks_set = True

    # ── Categorical plots: SuperPlot / Paired / Box / Bar / Grouped ───────
    else:
        work = df.copy()
        work["_y"] = pd.to_numeric(work[ycol], errors="coerce")
        if gcol is not None and gcol in work.columns:
            work = work.dropna(subset=["_y", gcol]).copy()
            groups = list(dict.fromkeys(work[gcol].astype(str).tolist()))
            grp_series = work[gcol].astype(str)
        else:
            work = work.dropna(subset=["_y"]).copy()
            groups = [ycol]
            work["_single_group"] = ycol
            gcol = "_single_group"
            grp_series = work[gcol]

        if work.empty or not groups:
            _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
            ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=5)
            _draw_notice(ax, "No numeric observations to plot.", preset, is_error=True)
            report.block("No numeric observations to plot.")
            return report

        x_pos = np.arange(len(groups), dtype=float)
        xtick_labels: list[str] = list(groups)
        title_pad = 5.0
        pseudo_rep = detect_pseudoreplication(cols, rows, subject_col=scol, condition_col=gcol)

        if ptype == "superplot":
            unit_col = scol
            if not unit_col or unit_col not in work.columns or not work[unit_col].notna().any():
                _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
                ax.set_title(title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=5)
                _draw_notice(
                    ax,
                    "SuperPlot requires a Biological Unit column\n(Animal/Donor/Subject) — assign Subject role or choose Unit.",
                    preset,
                    is_error=True,
                )
                report.block("SuperPlot requires a Biological Unit column (Animal/Donor/Subject).")
                return report

            units = list(dict.fromkeys(work[unit_col].dropna().astype(str).tolist()))
            if is_journal and raw_palette == DEFAULT_PALETTE:
                sp_palette = [apply_proofing_color(c, proof_mode) for c in JOURNAL_SUPERPLOT_PALETTE]
            else:
                sp_palette = palette
            u_colors = {u: sp_palette[i % len(sp_palette)] for i, u in enumerate(units)}
            u_markers = {u: OBS_MARKER_CYCLE[i % len(OBS_MARKER_CYCLE)] for i, u in enumerate(units)}
            n_u = len(units)
            min_units_grp = 999999
            xtick_labels = []
            unit_means_by_group: dict[str, dict[int, float]] = {u: {} for u in units}
            n_units_total = int(work[unit_col].nunique())
            n_cells_total = len(work)
            obs_layout = str(st.get("superplot_obs_layout", "jitter") or "jitter").strip().lower()
            center_mode = str(st.get("superplot_center", "mean") or "mean").strip().lower()
            split_col_raw = str(st.get("split_col", "") or "").strip()
            split_col = split_col_raw if (split_col_raw and split_col_raw in work.columns and split_col_raw not in (unit_col, gcol, ycol) and 2 <= work[split_col_raw].dropna().nunique() <= 4) else None

            # S10.4 Hierarchical variance partition & balance diagnostics
            hier = _compute_hierarchy_metrics(work, gcol, unit_col, "_y")
            if hier:
                report.metadata["hierarchy"] = hier
                if hier.get("imbalance_ratio", 1.0) >= 3.0:
                    report.warn(
                        f"Unbalanced replicates per {unit_col} "
                        f"({hier['min_obs_per_unit']}–{hier['max_obs_per_unit']} obs/unit) — verify with Mixed Effects LMM."
                    )

            y_span_sp = (float(work["_y"].min()), float(work["_y"].max()))
            if y_span_sp[1] <= y_span_sp[0]:
                y_span_sp = (y_span_sp[0] - 1.0, y_span_sp[1] + 1.0)

            def _unit_center(arr: np.ndarray) -> float:
                return float(np.median(arr)) if center_mode == "median" else float(np.mean(arr))

            def _summary_interval(uvals: np.ndarray) -> tuple[float, float, float]:
                if center_mode == "median" or error_mode == "iqr":
                    med = float(np.median(uvals))
                    q25 = float(np.percentile(uvals, 25)) if len(uvals) >= 2 else med
                    q75 = float(np.percentile(uvals, 75)) if len(uvals) >= 2 else med
                    return med, max(0.0, med - q25), max(0.0, q75 - med)
                m = float(np.mean(uvals))
                e = calc_err(uvals)
                return m, e, e

            if split_col:
                # Two-factor nested SuperPlot (Group × Subfactor)
                stroke_scale = max(1.0, preset.spine_lw / 0.65)
                sq_edge_lw = round(0.70 * stroke_scale, 2)
                dia_edge_lw = round(0.75 * stroke_scale, 2)
                obs_s = max(16.0, point_size * 0.50)
                dia_s = point_size * 1.04
                sub_levels = list(dict.fromkeys(work[split_col].dropna().astype(str).tolist()))
                n_sub = len(sub_levels)
                dodge_span = 0.24 if n_sub == 2 else 0.30
                sub_offsets = np.linspace(-dodge_span, dodge_span, n_sub)
                sub_colors = {sl: sp_palette[i % len(sp_palette)] for i, sl in enumerate(sub_levels)}
                sub_markers = {sl: OBS_MARKER_CYCLE[i % len(OBS_MARKER_CYCLE)] for i, sl in enumerate(sub_levels)}

                for gi, g in enumerate(groups):
                    gsub = work[grp_series == g]
                    grp_units = [u for u in units if (gsub[unit_col].astype(str) == u).any()]
                    min_units_grp = min(min_units_grp, len(grp_units))
                    # Per-unit mapping across sublevels within this group
                    per_u_pts: dict[str, list[tuple[float, float]]] = {}
                    for bi, sl in enumerate(sub_levels):
                        cx = gi + float(sub_offsets[bi])
                        csub = gsub[gsub[split_col].astype(str) == sl]
                        if csub.empty:
                            continue
                        if obs_layout == "violin":
                            _draw_half_violin(ax, cx, csub["_y"].to_numpy(dtype=float), sub_colors[sl], width=0.11, side="left", edge_lw=max(0.55, preset.spine_lw * 0.75), alpha=0.16, zorder=1)
                        offs = _beeswarm_offsets(csub["_y"].to_numpy(dtype=float), max_half_width=0.065, y_span=y_span_sp)
                        ax.scatter(
                            cx + offs,
                            csub["_y"].to_numpy(dtype=float),
                            s=obs_s,
                            marker=sub_markers[sl],
                            facecolor=to_rgba(sub_colors[sl], 0.32),
                            edgecolor=sub_colors[sl],
                            linewidths=sq_edge_lw,
                            zorder=3,
                        )
                        u_vals_cell: list[float] = []
                        for u in grp_units:
                            usub = csub[csub[unit_col].astype(str) == u]["_y"].to_numpy(dtype=float)
                            if len(usub) == 0:
                                continue
                            uv = _unit_center(usub)
                            u_vals_cell.append(uv)
                            per_u_pts.setdefault(u, []).append((cx, uv))
                            ax.scatter(
                                [cx],
                                [uv],
                                color=sub_colors[sl],
                                s=dia_s,
                                marker="D",
                                edgecolor=ink_dark,
                                linewidths=dia_edge_lw,
                                zorder=4,
                            )
                        if u_vals_cell:
                            m_val, elo, ehi = _summary_interval(np.asarray(u_vals_cell, dtype=float))
                            if elo > 0 or ehi > 0:
                                ax.errorbar([cx], [m_val], yerr=[[elo], [ehi]], color=ink_dark, elinewidth=preset.err_lw, capsize=preset.capsize, capthick=preset.err_lw, fmt="none", zorder=5)
                            ax.hlines(m_val, cx - 0.065, cx + 0.065, color=ink_dark, lw=preset.mean_lw, zorder=5)
                    if connect_units:
                        for u, pts in per_u_pts.items():
                            if len(pts) >= 2:
                                pts_s = sorted(pts, key=lambda t: t[0])
                                ax.plot([p[0] for p in pts_s], [p[1] for p in pts_s], color="#64748b", lw=max(0.65, preset.pair_lw * 0.8), alpha=0.55, zorder=2)
                    xtick_labels.append(g if not show_title else f"{g}\n(N={len(grp_units)}, {len(gsub)} obs)")

                custom_legend_handles = [
                    Line2D([], [], ls="none", marker=sub_markers[sl], markersize=round(max(4.6, math.sqrt(dia_s) * 0.85), 2),
                           markerfacecolor=sub_colors[sl], markeredgecolor=ink_dark, markeredgewidth=dia_edge_lw, label=sl)
                    for sl in sub_levels
                ] + [
                    Line2D([], [], ls="none", marker="D", markersize=round(max(4.4, math.sqrt(dia_s) * 0.80), 2),
                           markerfacecolor=INK_MUTED, markeredgecolor=ink_dark, markeredgewidth=dia_edge_lw, label=f"{unit_col} {center_mode}"),
                ]
                show_legend = True
                legend_kwargs = {
                    "frameon": False,
                    "fontsize": preset.legend_pt,
                    "loc": "best",
                    "handlelength": 1.25,
                    "borderaxespad": 0.55 if preset.box_spines else 0.25,
                    "handletextpad": 0.45,
                    "labelspacing": 0.28,
                }
                report.metadata["split_col"] = split_col
                report.metadata["split_levels"] = sub_levels
                title_pad = 6.0
            elif is_journal:
                sum_offset = 0.23
                stroke_scale = max(1.0, preset.spine_lw / 0.65)
                sq_edge_lw = round(0.70 * stroke_scale, 2)
                dia_edge_lw = round(0.75 * stroke_scale, 2)
                obs_s = max(18.0, point_size * 0.56)
                dia_s = point_size * 1.12
                for gi, g in enumerate(groups):
                    sub = work[grp_series == g]
                    grp_units = [u for u in units if (sub[unit_col].astype(str) == u).any()]
                    min_units_grp = min(min_units_grp, len(grp_units))
                    if obs_layout == "violin":
                        _draw_half_violin(ax, gi, sub["_y"].to_numpy(dtype=float), "#64748b", width=0.20, side="left", edge_lw=max(0.55, preset.spine_lw * 0.7), alpha=0.14, zorder=1)
                    rng_g = np.random.default_rng(300 + gi)
                    # Precompute beeswarm across full group if selected
                    grp_swarm: dict[int, float] = {}
                    if obs_layout in ("beeswarm", "violin"):
                        sub_vals = sub["_y"].to_numpy(dtype=float)
                        sw_offs = _beeswarm_offsets(sub_vals, max_half_width=0.115, y_span=y_span_sp)
                        grp_swarm = {int(idx): float(ox) for idx, ox in zip(sub.index, sw_offs)}
                    for ui, u in enumerate(units):
                        u_df = sub[sub[unit_col].astype(str) == u]
                        usub = u_df["_y"].to_numpy(dtype=float)
                        if len(usub) == 0:
                            continue
                        u_mean = _unit_center(usub)
                        unit_means_by_group[u][gi] = u_mean
                        if obs_layout in ("beeswarm", "violin"):
                            jx = np.array([gi + grp_swarm.get(int(idx), 0.0) for idx in u_df.index], dtype=float)
                        elif len(usub) == 2:
                            jx = gi + np.array([-0.085, 0.085])
                        elif len(usub) == 1:
                            jx = np.array([gi - 0.07])
                        else:
                            jx = gi + rng_g.uniform(-0.09, 0.09, size=len(usub))
                        ax.scatter(
                            jx,
                            usub,
                            s=obs_s,
                            marker="s",
                            facecolor=to_rgba(u_colors[u], 0.34),
                            edgecolor=u_colors[u],
                            linewidths=sq_edge_lw,
                            zorder=3,
                        )
                        ax.scatter(
                            [gi],
                            [u_mean],
                            color=u_colors[u],
                            s=dia_s,
                            marker="D",
                            edgecolor=ink_dark,
                            linewidths=dia_edge_lw,
                            zorder=4,
                        )
                    umeans = (sub.groupby(unit_col)["_y"].median() if center_mode == "median" else sub.groupby(unit_col)["_y"].mean()).to_numpy(dtype=float)
                    if len(umeans) > 0:
                        m_val, elo, ehi = _summary_interval(umeans)
                        sx = gi + sum_offset
                        if elo > 0 or ehi > 0:
                            ax.errorbar(
                                [sx],
                                [m_val],
                                yerr=[[elo], [ehi]],
                                color=ink_dark,
                                elinewidth=preset.err_lw,
                                capsize=preset.capsize,
                                capthick=preset.err_lw,
                                fmt="none",
                                zorder=3,
                            )
                        ax.hlines(m_val, sx - 0.075, sx + 0.075, color=ink_dark, lw=preset.mean_lw, zorder=3)
                    xtick_labels.append(g if not show_title else f"{g}\n(N={len(grp_units)}, {len(sub)} obs)")

                if connect_units and len(groups) >= 2:
                    for ui, u in enumerate(units):
                        gmap = unit_means_by_group[u]
                        u_ls = LINESTYLE_CYCLE[ui % len(LINESTYLE_CYCLE)] if preset.bw_linestyles else "-"
                        for gi in range(len(groups) - 1):
                            if gi in gmap and (gi + 1) in gmap:
                                ax.plot(
                                    [gi, gi + 1],
                                    [gmap[gi], gmap[gi + 1]],
                                    color=u_colors[u],
                                    linestyle=u_ls,
                                    lw=preset.pair_lw,
                                    alpha=0.82,
                                    zorder=2,
                                )

                max_u_show = 6
                dia_ms = round(max(5.0, math.sqrt(dia_s) * 0.90), 2)
                sq_ms = round(max(3.9, math.sqrt(obs_s) * 0.88), 2)
                center_lbl = "Median" if center_mode == "median" else "Mean"
                err_tag = "IQR" if (center_mode == "median" or error_mode == "iqr") else err_short
                custom_legend_handles = [
                    Line2D(
                        [], [], ls="none", marker="D", markersize=dia_ms,
                        markerfacecolor=u_colors[u], markeredgecolor=ink_dark,
                        markeredgewidth=dia_edge_lw, label=_expand_unit_legend_label(u, unit_col),
                    )
                    for u in units[:max_u_show]
                ]
                if len(units) > max_u_show:
                    custom_legend_handles.append(
                        Line2D([], [], ls="none", marker="none", label=f"+{len(units) - max_u_show} more")
                    )
                custom_legend_handles += [
                    Line2D(
                        [], [], ls="none", marker="s", markersize=sq_ms,
                        markerfacecolor=to_rgba("#64748b", 0.34), markeredgecolor="#475569",
                        markeredgewidth=sq_edge_lw, label="Single observation",
                    ),
                    Line2D(
                        [], [], color=ink_dark, lw=preset.mean_lw, marker="|",
                        markersize=round(max(5.8, preset.legend_pt * 0.82), 2),
                        markeredgewidth=preset.err_lw, label=f"{center_lbl} ± {err_tag}",
                    ),
                ]
                show_legend = True
                legend_kwargs = {
                    "frameon": False,
                    "fontsize": preset.legend_pt,
                    "loc": "best",
                    "handlelength": 1.25,
                    "borderaxespad": 0.55 if preset.box_spines else 0.22,
                    "handletextpad": 0.45,
                    "labelspacing": 0.28,
                }
                title_pad = 6.0
            else:
                lane_offsets = np.linspace(-0.14, 0.14, n_u) if n_u > 1 else np.array([0.0])
                for gi, g in enumerate(groups):
                    sub = work[grp_series == g]
                    grp_units = [u for u in units if (sub[unit_col].astype(str) == u).any()]
                    min_units_grp = min(min_units_grp, len(grp_units))
                    rng_g = np.random.default_rng(300 + gi)
                    for ui, u in enumerate(units):
                        usub = sub[sub[unit_col].astype(str) == u]["_y"].to_numpy(dtype=float)
                        if len(usub) == 0:
                            continue
                        u_mean = float(np.mean(usub))
                        unit_means_by_group[u][gi] = u_mean
                        jitter_span = 0.045 if n_u > 1 else 0.10
                        jx = gi + lane_offsets[ui] + rng_g.uniform(-jitter_span, jitter_span, size=len(usub))
                        ax.scatter(
                            jx,
                            usub,
                            color=u_colors[u],
                            marker=u_markers[u],
                            alpha=0.52,
                            s=point_size * 0.62,
                            edgecolor="none",
                            zorder=2,
                        )
                        ax.scatter(
                            [gi + lane_offsets[ui]],
                            [u_mean],
                            color=u_colors[u],
                            s=point_size * 1.9,
                            marker="D",
                            edgecolor=ink_dark,
                            linewidth=max(0.75, preset.spine_lw),
                            zorder=4,
                        )
                    umeans = sub.groupby(unit_col)["_y"].mean().to_numpy(dtype=float)
                    if len(umeans) > 0:
                        m_val = float(np.mean(umeans))
                        err = calc_err(umeans)
                        ax.plot(
                            [gi - preset.mean_half_width, gi + preset.mean_half_width],
                            [m_val, m_val],
                            color=ink_dark,
                            lw=preset.mean_lw,
                            zorder=5,
                        )
                        if err > 0:
                            ax.errorbar(
                                [gi],
                                [m_val],
                                yerr=[err],
                                color=ink_dark,
                                capsize=preset.capsize,
                                lw=preset.err_lw,
                                capthick=preset.err_lw,
                                zorder=5,
                            )
                    xtick_labels.append(f"{g}\n(N={len(grp_units)}, {len(sub)} obs)")

                # Optional biological-unit trend lines (only across consecutive present groups)
                if connect_units and len(groups) >= 2:
                    for ui, u in enumerate(units):
                        gmap = unit_means_by_group[u]
                        for gi in range(len(groups) - 1):
                            if gi in gmap and (gi + 1) in gmap:
                                ax.plot(
                                    [gi + lane_offsets[ui], (gi + 1) + lane_offsets[ui]],
                                    [gmap[gi], gmap[gi + 1]],
                                    color=u_colors[u],
                                    lw=max(0.75, preset.pair_lw),
                                    alpha=0.48,
                                    zorder=3,
                                )

                obs_lbl = subunit_cols[0].lower() if subunit_cols else "obs"
                unit_lbl_cap = f"{unit_col} mean"
                # Explicit two-part legend: role shapes + per-unit colors/shapes
                custom_legend_handles = [
                    Line2D([0], [0], marker="o", color="none", markerfacecolor=INK_MUTED, alpha=0.55,
                           markersize=max(3.8, math.sqrt(point_size) * 0.65), label=f"Observation ({obs_lbl})"),
                    Line2D([0], [0], marker="D", color="none", markerfacecolor=INK_MUTED, markeredgecolor=ink_dark,
                           markeredgewidth=max(0.75, preset.spine_lw), markersize=max(5.0, math.sqrt(point_size) * 0.90), label=unit_lbl_cap),
                ]
                max_u_show = 6
                for u in units[:max_u_show]:
                    custom_legend_handles.append(
                        Line2D([0], [0], marker=u_markers[u], color="none", markerfacecolor=u_colors[u],
                               markeredgecolor=ink_dark, markeredgewidth=0.5,
                               markersize=max(4.0, math.sqrt(point_size) * 0.72), label=u)
                    )
                if len(units) > max_u_show:
                    custom_legend_handles.append(
                        Line2D([0], [0], marker="none", color="none", label=f"+{len(units) - max_u_show} more")
                    )
                show_legend = True
                ncol_leg = 2 if is_compact else min(4, len(custom_legend_handles))
                legend_kwargs.update({"loc": "lower center", "bbox_to_anchor": (0.5, 1.01), "ncol": ncol_leg})
                n_leg_rows = math.ceil(len(custom_legend_handles) / max(ncol_leg, 1))
                title_pad = 10.0 + n_leg_rows * (preset.legend_pt * 1.45)

            if min_units_grp < 2:
                report.warn(f"At least one group has fewer than 2 {unit_col}s — {err_short} across biological units is undefined.")

            footnotes.append(f"Mean ± {err_short} across {unit_col} means (N={n_units_total}, {n_cells_total} obs)")
            report.metadata.update({"n_units": n_units_total, "n_obs": n_cells_total, "unit_col": unit_col, "error_mode": error_mode})
            if not show_title:
                ax.set_title("")
            elif is_compact:
                ax.set_title(safe_title, fontsize=preset.title_pt, color=ink_dark, pad=title_pad)
            else:
                unit_pl = _pluralize_unit(unit_col, n_units_total)
                ax.set_title(
                    f"{safe_title}  (SuperPlot: N={n_units_total} {unit_pl}, {n_cells_total} obs, {err_short})",
                    fontsize=preset.title_pt,
                    color=ink_dark,
                    pad=title_pad,
                )

        elif ptype == "paired":
            # Require explicit/structural pairing column — NO silent Row_ID fallback!
            pair_col = scol or (subunit_cols[0] if subunit_cols else None)
            if len(groups) < 2 or not pair_col or pair_col not in work.columns or not work[pair_col].notna().any():
                _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
                ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=5)
                msg = (
                    "Paired plot requires at least 2 groups\nand a Subject / Pairing column."
                    if len(groups) < 2
                    else "Paired plot requires a verified Subject / Pairing column\n— choose Unit / Pairing in Customize graph."
                )
                _draw_notice(ax, msg, preset, is_error=True)
                report.block(msg.replace("\n", " "))
                return report

            # Check multiplicity per (pair_col, group) — NEVER use aggfunc="first"!
            grp_counts = work.groupby([pair_col, gcol]).size()
            max_mult = int(grp_counts.max()) if not grp_counts.empty else 0
            if max_mult > 1:
                piv = work.pivot_table(index=pair_col, columns=gcol, values="_y", aggfunc="mean")
                agg_label = f"{pair_col} means (from {len(work)} obs)"
                report.warn(f"Multiple observations per ({pair_col}, {gcol}) — aggregated explicitly to {pair_col} means.")
            else:
                piv = work.pivot_table(index=pair_col, columns=gcol, values="_y", aggfunc="mean")
                agg_label = f"1:1 by {pair_col}"
            piv = piv.reindex(columns=[g for g in groups if g in piv.columns])
            if len(piv.columns) < 2:
                _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
                ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=5)
                _draw_notice(ax, "Paired plot requires at least 2 populated groups.", preset, is_error=True)
                report.block("Paired plot requires at least 2 populated groups.")
                return report

            valid_matrix = ~piv.isna().to_numpy()
            row_valid_counts = valid_matrix.sum(axis=1)
            n_units_all = int(len(piv))
            n_complete_pairs = int((row_valid_counts == len(piv.columns)).sum())
            n_paired_any = int((row_valid_counts >= 2).sum())
            n_incomplete_units = n_units_all - n_complete_pairs
            n_missing_cells = int((~valid_matrix).sum())

            if n_paired_any == 0:
                _apply_axis_chrome(ax, preset, is_numeric_x=False, log_x=False, log_y=False, show_grid=False)
                ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=5)
                _draw_notice(ax, f"No verified pairs found in '{pair_col}' (0 overlapping units).", preset, is_error=True)
                report.block(f"Paired plot has 0 verified pairs across groups for '{pair_col}'.")
                return report

            if n_incomplete_units > 0:
                report.warn(f"{n_incomplete_units} incomplete {pair_col}(s) ({n_missing_cells} missing cell(s)) — broken/hollow markers shown.")

            # Connect ONLY consecutive valid pairs (never bridge across missing intermediate level)
            pair_line_col = apply_proofing_color("#64748b", proof_mode)
            for row_idx in range(n_units_all):
                vals = piv.iloc[row_idx].to_numpy(dtype=float)
                for gi in range(len(piv.columns) - 1):
                    if math.isfinite(vals[gi]) and math.isfinite(vals[gi + 1]):
                        ax.plot(
                            [gi, gi + 1],
                            [vals[gi], vals[gi + 1]],
                            color=pair_line_col,
                            lw=max(0.75, preset.pair_lw),
                            alpha=0.72,
                            zorder=1,
                        )

            xtick_labels = []
            for gi, g in enumerate(piv.columns):
                col_vals = piv[g].to_numpy(dtype=float)
                col_c = palette[gi % len(palette)]
                mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
                paired_mask = np.isfinite(col_vals) & (row_valid_counts >= 2)
                unpaired_mask = np.isfinite(col_vals) & (row_valid_counts < 2)
                if paired_mask.any():
                    ax.scatter(
                        np.full(int(paired_mask.sum()), gi, dtype=float),
                        col_vals[paired_mask],
                        color=col_c,
                        marker=mk,
                        s=point_size * 1.05,
                        alpha=0.92,
                        edgecolor="#ffffff",
                        linewidth=0.6,
                        zorder=3,
                    )
                if unpaired_mask.any():
                    ax.scatter(
                        np.full(int(unpaired_mask.sum()), gi, dtype=float),
                        col_vals[unpaired_mask],
                        facecolor="#ffffff",
                        edgecolor=col_c,
                        marker=mk,
                        s=point_size * 1.05,
                        linewidth=max(0.95, preset.spine_lw),
                        zorder=3,
                    )
                fin = col_vals[np.isfinite(col_vals)]
                if len(fin) > 0:
                    m_val = float(np.mean(fin))
                    mx = (gi - 0.14 if gi == 0 else (gi + 0.14 if gi == len(piv.columns) - 1 else gi)) if is_journal else gi
                    ax.plot(
                        [mx - preset.mean_half_width, mx + preset.mean_half_width],
                        [m_val, m_val],
                        color=ink_dark,
                        lw=preset.mean_lw,
                        zorder=4,
                    )
                xtick_labels.append(g if (is_journal and not show_title) else f"{g}\n(N={len(fin)})")

            x_pos = np.arange(len(piv.columns), dtype=float)
            groups = list(piv.columns)
            miss_note = f", {n_incomplete_units} incomplete" if n_incomplete_units > 0 else ""
            footnotes.append(f"Paired: {agg_label}; {n_complete_pairs} complete{miss_note}")
            report.metadata.update({
                "pair_col": pair_col,
                "aggregation": agg_label,
                "n_complete_pairs": n_complete_pairs,
                "n_incomplete_units": n_incomplete_units,
                "n_missing_cells": n_missing_cells,
            })
            if n_incomplete_units > 0:
                custom_legend_handles = [
                    Line2D([0], [0], marker="o", color="none", markerfacecolor=INK_MUTED, markeredgecolor="#ffffff",
                           markersize=max(4.0, math.sqrt(point_size) * 0.72), label="Paired"),
                    Line2D([0], [0], marker="o", color="none", markerfacecolor="#ffffff", markeredgecolor=INK_MUTED,
                           markeredgewidth=1.0, markersize=max(4.0, math.sqrt(point_size) * 0.72), label="Unpaired (missing)"),
                ]
                show_legend = True
                legend_kwargs.update({"loc": "lower center", "bbox_to_anchor": (0.5, 1.01), "ncol": 2})
                title_pad = 16.0
            ax.set_title("" if not show_title else (safe_title if is_compact else f"{safe_title}  (Paired by {pair_col})"), fontsize=preset.title_pt, color=ink_dark, pad=title_pad if show_title else 4)

        elif ptype == "distribution":
            data_list = [work[grp_series == g]["_y"].to_numpy(dtype=float) for g in groups]
            small_n_groups = [g for g, ys in zip(groups, data_list) if len(ys) < 5]
            if small_n_groups:
                report.warn(f"Very small n (<5) in {', '.join(small_n_groups)} — showing points + median instead of box.")

            xtick_labels = []
            for gi, (g, ys) in enumerate(zip(groups, data_list)):
                if len(ys) == 0:
                    xtick_labels.append(f"{g}\n(n=0)")
                    continue
                col_c = palette[gi % len(palette)]
                mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
                if len(ys) >= 5:
                    bp = ax.boxplot(
                        [ys],
                        positions=[gi],
                        widths=0.44,
                        patch_artist=True,
                        showfliers=False,
                        whis=1.5,
                        medianprops={"color": ink_dark, "linewidth": preset.median_lw},
                        whiskerprops={"color": ink_dark, "linewidth": max(0.85, preset.err_lw * 0.9)},
                        capprops={"color": ink_dark, "linewidth": max(0.85, preset.err_lw * 0.9)},
                        boxprops={"edgecolor": col_c, "linewidth": max(0.9, preset.spine_lw)},
                    )
                    bp["boxes"][0].set_facecolor(col_c)
                    bp["boxes"][0].set_alpha(0.20)
                else:
                    # Honest very-small-n alternative: bold median line, no quartile box
                    med = float(np.median(ys))
                    ax.plot(
                        [gi - preset.mean_half_width, gi + preset.mean_half_width],
                        [med, med],
                        color=ink_dark,
                        lw=preset.median_lw,
                        zorder=4,
                    )
                if is_journal:
                    y_span_d = (float(work["_y"].min()), float(work["_y"].max()))
                    jx = gi + _beeswarm_offsets(ys, max_half_width=0.10, y_span=y_span_d)
                else:
                    rng_g = np.random.default_rng(200 + gi)
                    jx = gi + rng_g.uniform(-0.12, 0.12, size=len(ys))
                ax.scatter(
                    jx,
                    ys,
                    color=col_c,
                    marker=mk,
                    s=(point_size * 0.78) if is_journal else (point_size * 0.85),
                    alpha=alpha,
                    edgecolor="#ffffff",
                    linewidth=0.65 if is_journal else 0.55,
                    zorder=3,
                )
                if pseudo_rep.is_detected and scol and scol in work.columns:
                    ug = int(work[grp_series == g][scol].dropna().nunique())
                    xtick_labels.append(f"{g}\n(N={ug}, {len(ys)} obs)")
                else:
                    xtick_labels.append(g if (is_journal and not show_title) else f"{g}\n(n={len(ys)})")

            if small_n_groups:
                footnotes.append("Median line; n<5 shown as points only")
            else:
                footnotes.append("Box: IQR, line: median, whiskers: 1.5×IQR")
            if pseudo_rep.is_detected and scol:
                report.warn(f"Nested data detected ({pseudo_rep.n_observations} obs in {pseudo_rep.n_units} {scol}s) — do not treat observations as independent animals; consider SuperPlot.")
                footnotes.append(f"obs-level; {pseudo_rep.n_units} {scol}s")
            ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=title_pad if show_title else 4)

        elif ptype == "bar_points":
            all_vals = work["_y"].to_numpy(dtype=float)
            min_n = min((len(work[grp_series == g]) for g in groups), default=0)
            if min_n < 6:
                report.warn(f"Small n (min n={min_n}) — points + interval (Grouped scatter) is preferred over bar charts.")
            if log_y:
                report.warn("Log Y axis is discouraged on bar charts (zero baseline cannot be represented).")
            if ymin_ov is not None and float(ymin_ov) > 0 and np.all(all_vals >= 0):
                report.warn(f"Bar chart Y-axis truncated (ymin={ymin_ov} > 0) — bars should start at 0.")

            xtick_labels = []
            for gi, g in enumerate(groups):
                ys = work[grp_series == g]["_y"].to_numpy(dtype=float)
                if len(ys) == 0:
                    xtick_labels.append(f"{g}\n(n=0)")
                    continue
                col_c = palette[gi % len(palette)]
                mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
                m_val = float(np.mean(ys))
                err = calc_err(ys)
                ax.bar(
                    [gi],
                    [m_val],
                    width=0.50,
                    facecolor=to_rgba(col_c, 0.22),
                    edgecolor=col_c,
                    linewidth=max(0.95, preset.spine_lw),
                    zorder=1,
                )
                if is_journal:
                    y_span_b = (float(work["_y"].min()), float(work["_y"].max()))
                    jx = gi + _beeswarm_offsets(ys, max_half_width=0.10, y_span=y_span_b)
                else:
                    rng_g = np.random.default_rng(150 + gi)
                    jx = gi + rng_g.uniform(-0.12, 0.12, size=len(ys))
                ax.scatter(
                    jx,
                    ys,
                    color=col_c,
                    marker=mk,
                    s=(point_size * 0.78) if is_journal else (point_size * 0.85),
                    alpha=alpha,
                    edgecolor="#ffffff",
                    linewidth=0.65 if is_journal else 0.55,
                    zorder=3,
                )
                if err > 0:
                    ax.errorbar(
                        [gi],
                        [m_val],
                        yerr=[err],
                        color=ink_dark,
                        capsize=preset.capsize,
                        lw=preset.err_lw,
                        capthick=preset.err_lw,
                        zorder=4,
                    )
                if pseudo_rep.is_detected and scol and scol in work.columns:
                    ug = int(work[grp_series == g][scol].dropna().nunique())
                    xtick_labels.append(f"{g}\n(N={ug}, {len(ys)} obs)")
                else:
                    xtick_labels.append(g if (is_journal and not show_title) else f"{g}\n(n={len(ys)})")

            # Anchor zero baseline on Y for bar charts when linear scale and no user override
            if not log_y and ymin_ov is None and ymax_ov is None:
                cur_lo, cur_hi = ax.get_ylim()
                if np.all(all_vals >= 0):
                    ax.set_ylim(0.0, cur_hi * 1.05)
                elif np.all(all_vals <= 0):
                    ax.set_ylim(cur_lo * 1.05, 0.0)
                else:
                    ax.axhline(0.0, color=ink_dark, lw=max(0.75, preset.spine_lw), zorder=2)

            if pseudo_rep.is_detected and scol:
                report.warn(f"Nested data detected ({pseudo_rep.n_observations} obs in {pseudo_rep.n_units} {scol}s) — do not treat observations as independent animals; consider SuperPlot.")
                footnotes.append(f"Bars: mean ± {err_short} (obs-level; {pseudo_rep.n_units} {scol}s)")
            else:
                unit_n = "obs" if subunit_cols else "n"
                note = f"Bars: mean ± {err_short} ({unit_n})"
                if min_n < 6:
                    note += "; small n"
                footnotes.append(note)
            ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=title_pad if show_title else 4)

        else:  # grouped_scatter
            xtick_labels = []
            for gi, g in enumerate(groups):
                ys = work[grp_series == g]["_y"].to_numpy(dtype=float)
                if len(ys) == 0:
                    xtick_labels.append(f"{g}\n(n=0)")
                    continue
                col_c = palette[gi % len(palette)]
                mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
                if is_journal:
                    y_span_g = (float(work["_y"].min()), float(work["_y"].max()))
                    jx = gi + _beeswarm_offsets(ys, max_half_width=0.10, y_span=y_span_g)
                    edge_lw_g = round(0.72 * max(1.0, preset.spine_lw / 0.65), 2)
                    ax.scatter(
                        jx,
                        ys,
                        marker=mk,
                        s=point_size * 0.85,
                        facecolor=to_rgba(col_c, 0.36),
                        edgecolor=col_c,
                        linewidths=edge_lw_g,
                        zorder=3,
                    )
                    m_val = float(np.mean(ys))
                    err = calc_err(ys)
                    sx = gi + (0.19 if len(groups) <= 4 else 0.0)
                    ax.plot(
                        [sx - preset.mean_half_width, sx + preset.mean_half_width],
                        [m_val, m_val],
                        color=ink_dark,
                        lw=preset.mean_lw,
                        zorder=4,
                    )
                    if err > 0:
                        ax.errorbar(
                            [sx],
                            [m_val],
                            yerr=[err],
                            color=ink_dark,
                            capsize=preset.capsize,
                            lw=preset.err_lw,
                            capthick=preset.err_lw,
                            fmt="none",
                            zorder=4,
                        )
                else:
                    rng_g = np.random.default_rng(100 + gi)
                    jx = gi + rng_g.uniform(-0.12, 0.12, size=len(ys))
                    ax.scatter(
                        jx,
                        ys,
                        color=col_c,
                        marker=mk,
                        s=point_size,
                        alpha=alpha,
                        edgecolor="#ffffff",
                        linewidth=0.55,
                        zorder=3,
                    )
                    m_val = float(np.mean(ys))
                    err = calc_err(ys)
                    ax.plot(
                        [gi - preset.mean_half_width, gi + preset.mean_half_width],
                        [m_val, m_val],
                        color=ink_dark,
                        lw=preset.mean_lw,
                        zorder=4,
                    )
                    if err > 0:
                        ax.errorbar(
                            [gi],
                            [m_val],
                            yerr=[err],
                            color=ink_dark,
                            capsize=preset.capsize,
                            lw=preset.err_lw,
                            capthick=preset.err_lw,
                            zorder=4,
                        )
                if pseudo_rep.is_detected and scol and scol in work.columns:
                    ug = int(work[grp_series == g][scol].dropna().nunique())
                    xtick_labels.append(f"{g}\n(N={ug}, {len(ys)} obs)")
                else:
                    xtick_labels.append(g if (is_journal and not show_title) else f"{g}\n(n={len(ys)})")

            if pseudo_rep.is_detected and scol:
                report.warn(f"Nested data detected ({pseudo_rep.n_observations} obs in {pseudo_rep.n_units} {scol}s) — do not treat observations as independent animals; consider SuperPlot.")
                footnotes.append(f"Mean ± {err_short} (obs-level; {pseudo_rep.n_units} {scol}s, not independent)")
            else:
                footnotes.append(f"Mean ± {err_short}")
            ax.set_title(safe_title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=title_pad if show_title else 4)

        ax.set_xticks(x_pos)
        ax.set_xticklabels(xtick_labels, fontsize=preset.tick_pt, color=ink_dark)
        if ptype == "superplot" and is_journal:
            ax.set_xlim(-0.30, len(groups) - 1 + 0.42)
        elif ptype == "grouped_scatter" and is_journal and len(groups) <= 4:
            ax.set_xlim(-0.32, len(groups) - 1 + 0.38)
        elif is_journal:
            ax.set_xlim(-0.38, len(groups) - 1 + 0.38)
        else:
            ax.set_xlim(-0.55, len(groups) - 0.45)
        y_src_col = ycol
        if is_journal and not ylabel_ov and ycol.strip().lower() in {"value", "val", "y", "response", "response_1"}:
            if len(groups) == 1 and groups[0] not in ("Data", "Trace", "Value", "Response_1"):
                y_src_col = groups[0]
            else:
                t_lbl = _clean_title_for_y_label(title)
                if t_lbl:
                    y_src_col = t_lbl
        ylab = _format_axis_label(y_src_col, ylabel_ov, y_unit, ptype=ptype, sanitize_arial=is_journal)
        ax.set_ylabel(ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=2.0 if is_journal else 3.0)
        _set_axis_label_with_note(ax, xlabel_ov, [] if (is_journal and not show_title) else footnotes, preset)
        report.metadata["groups"] = list(groups)

        # Statistical comparison brackets (verified runs and/or explicit manual annotations)
        brackets_drawn = _resolve_and_draw_brackets(
            ax,
            groups,
            st,
            stat_brackets,
            preset,
            ink_dark,
            report,
            is_journal=is_journal,
        )

        if (
            is_journal
            and not log_y
            and ymin_ov is None
            and ymax_ov is None
            and ptype != "bar_points"
            and not brackets_drawn
        ):
            nice = _nice_journal_ylim(work["_y"].to_numpy(dtype=float))
            if nice is not None:
                lo_t, hi_t, ticks = nice
                ax.set_ylim(lo_t, hi_t)
                ax.set_yticks(ticks)
                custom_yticks_set = True

    if log_y:
        ax.set_yscale("log")
    cx_main, cy_main = _apply_axis_limits_and_ticks(
        ax,
        is_numeric_x=is_numeric_x,
        log_x=(log_x and is_numeric_x),
        log_y=log_y,
        xmin_ov=xmin_ov,
        xmax_ov=xmax_ov,
        ymin_ov=ymin_ov,
        ymax_ov=ymax_ov,
        x_step=x_step_ov,
        y_step=y_step_ov,
        report=report,
    )
    custom_yticks_set = custom_yticks_set or cy_main

    _apply_legend_loc_override(legend_kwargs, st)
    if show_legend:
        if custom_legend_handles:
            ax.legend(handles=custom_legend_handles, **legend_kwargs)
        else:
            handles, labels = ax.get_legend_handles_labels()
            if handles:
                ax.legend(handles, labels, **legend_kwargs)

    _apply_axis_chrome(
        ax,
        preset,
        is_numeric_x=is_numeric_x,
        log_x=(log_x and is_numeric_x),
        log_y=log_y,
        show_grid=show_grid,
        keep_custom_yticks=custom_yticks_set,
        keep_custom_xticks=cx_main,
    )
    return report


def build_figure_caption(
    title: str,
    cols: list[ColumnMeta],
    rows: list[list[Any]],
    ptype: str = "grouped_scatter",
    style: dict[str, Any] | None = None,
    verified_fit: dict[str, Any] | None = None,
    report: PlotReport | None = None,
) -> str:
    """Generate a concise publication-ready figure caption with sample sizes & print dimensions."""
    st = style or {}
    preset = _resolve_preset(st)
    err_mode = str(st.get("error_bars", "sd") or "sd")
    err_lbl = {"sd": "SD", "sem": "SEM", "ci95": "95% CI", "none": "mean only"}.get(err_mode, err_mode)
    dim_txt = f"{int(round(preset.width_mm))} × {int(round(preset.height_mm))} mm"

    meta = report.metadata if report is not None else {}
    n_obs = meta.get("n_obs", meta.get("n_points"))
    n_units = meta.get("n_units")
    unit_col = meta.get("unit_col")
    if (n_obs is None or (ptype == "superplot" and n_units is None)) and cols and rows:
        df = pd.DataFrame(rows, columns=[c.name for c in cols])
        val_cols = [c.name for c in cols if c.role == ColumnRole.VALUE]
        ycol = str(st.get("y_col", "") or "") or (val_cols[0] if val_cols else cols[-1].name)
        if ycol in df.columns:
            num_y = pd.to_numeric(df[ycol], errors="coerce")
            valid_df = df[num_y.notna()]
            if n_obs is None:
                n_obs = int(len(valid_df))
            subj_cols = [c.name for c in cols if c.role == ColumnRole.SUBJECT]
            scol = str(st.get("unit_col", "") or "") or (subj_cols[0] if subj_cols else None)
            if ptype == "superplot" and scol and scol in valid_df.columns:
                n_units = int(valid_df[scol].dropna().nunique())
                unit_col = scol

    parts: list[str] = [f"{title} ({ptype.replace('_', ' ')})."]
    if ptype == "superplot" and n_units is not None and n_obs is not None:
        unit_name = unit_col or "biological unit"
        hier = meta.get("hierarchy") or {}
        icc_txt = f" ICC = {hier['icc']:.2f}." if hier.get("icc") is not None else ""
        parts.append(
            f"SuperPlot showing individual observations (n = {n_obs}) nested within N = {n_units} {unit_name}s; "
            f"diamonds = unit means, squares = single observations, offset bars = Mean ± {err_lbl}.{icc_txt}"
        )
    elif ptype == "kinetic_trace":
        n_tr = meta.get("n_traces")
        sb_txt = " Calibration shown as L-shaped scale bar." if meta.get("scale_bar_mode") else ""
        drug = meta.get("drug_perfusion")
        dr_txt = f" Drug bar: {drug['label']} ({drug['start']:g}–{drug['end']:g})." if drug else ""
        pac = meta.get("pacing_events")
        pa_txt = f" Pacing markers: {pac} stimuli." if pac else ""
        parts.append(f"Ensemble kinetic trace showing Mean ± {err_lbl} ribbon" + (f" with {n_tr} individual traces." if n_tr else ".") + sb_txt + dr_txt + pa_txt)
    elif ptype == "spark_rate":
        n_z = meta.get("n_zero_cells", 0)
        off_c = meta.get("offset_col", "offset")
        parts.append(
            f"Event rate normalized to exposure '{off_c}' (n = {n_obs if n_obs is not None else '—'}, "
            f"zero-event cells retained: {n_z}, total events = {meta.get('total_events', '—')})."
        )
    elif ptype == "bland_altman":
        parts.append(
            f"Bland–Altman agreement ({meta.get('method_a', 'A')} vs {meta.get('method_b', 'B')}, n = {meta.get('n_pairs', n_obs)} pairs): "
            f"Bias = {_fmt_num(meta.get('bias'))}, 95% LoA [{_fmt_num(meta.get('loa_low'))}, {_fmt_num(meta.get('loa_high'))}]."
        )
    elif ptype == "poincare":
        parts.append(
            f"Poincaré beat-to-beat plot (n = {meta.get('n_pairs', n_obs)} consecutive pairs, gaps skipped = {meta.get('n_gaps_skipped', 0)}): "
            f"SD1 = {_fmt_num(meta.get('sd1'))}, SD2 = {_fmt_num(meta.get('sd2'))}, SD1/SD2 = {meta.get('sd1_sd2_ratio', 0):.2f}."
        )
    elif ptype == "restitution":
        ms = meta.get("max_slope")
        ms_txt = f" Max empirical slope = {ms:.2f}." if ms is not None else ""
        parts.append(f"Restitution curve showing Mean ± {err_lbl}.{ms_txt}")
    elif ptype == "paired":
        agg = meta.get("aggregation", "paired")
        cp = meta.get("n_complete_pairs")
        inc = meta.get("n_incomplete_units", 0)
        parts.append(f"Paired plot ({agg}); complete pairs = {cp}, incomplete = {inc}.")
    elif ptype in ("xy", "xy_line"):
        if n_obs is not None:
            parts.append(f"n = {n_obs} observations.")
        if meta.get("fit_caption"):
            parts.append(str(meta["fit_caption"]).replace("\n", ", ") + ".")
        elif verified_fit is not None and st.get("fit_mode", "none") != "none":
            parts.append(f"Verified fit ({verified_fit.get('model', '')}).")
    elif ptype == "distribution":
        parts.append(f"Box shows IQR, bold line shows median, whiskers show 1.5×IQR (n = {n_obs if n_obs is not None else '—'}).")
    else:
        parts.append(f"Mean ± {err_lbl} (n = {n_obs if n_obs is not None else '—'}).")

    n_br = int(meta.get("n_brackets_drawn", 0) or 0)
    if n_br > 0:
        n_ver = int(meta.get("n_verified_brackets", 0) or 0)
        n_man = int(meta.get("n_manual_brackets", 0) or 0)
        if n_ver and n_man:
            parts.append(f"Brackets: {n_ver} verified, {n_man} manual.")
        elif n_man:
            parts.append(f"Brackets: {n_man} manual annotation(s) (not linked to verified run).")
        else:
            parts.append(f"Brackets: {n_ver} verified comparison(s).")

    parts.append(f"Layout size: {dim_txt}.")
    return " ".join(parts)


# ── S10.2 Exact Export Verification & S10.3 Scientific Figure Audit ──────────

def verify_exported_file(
    output_path: str | Path,
    fmt: str,
    expected_width_mm: float,
    expected_height_mm: float,
    expected_dpi: int | None = None,
) -> dict[str, Any]:
    """Verify exact physical dimensions, font embedding, DPI, and non-blank content."""
    import re as _re
    import xml.etree.ElementTree as _ET
    from PIL import Image

    p = Path(output_path)
    fmt_l = fmt.strip().lower()
    checks: list[dict[str, Any]] = []
    issues: list[str] = []
    details: dict[str, Any] = {
        "path": str(p),
        "format": fmt_l,
        "expected_width_mm": float(expected_width_mm),
        "expected_height_mm": float(expected_height_mm),
        "expected_dpi": expected_dpi,
    }

    if not p.is_file() or p.stat().st_size == 0:
        return {
            "verified": False,
            "format": fmt_l,
            "issues": ["Exported file is missing or empty."],
            "checks": [{"name": "file_exists", "passed": False, "detail": "missing or 0 bytes"}],
            "details": details,
        }
    file_bytes = p.stat().st_size
    details["size_bytes"] = file_bytes
    checks.append({"name": "file_exists", "passed": True, "detail": f"{file_bytes} bytes"})

    if fmt_l == "pdf":
        raw = p.read_bytes()
        is_pdf = raw.startswith(b"%PDF-")
        checks.append({"name": "pdf_header", "passed": is_pdf, "detail": "valid %PDF-" if is_pdf else "bad header"})
        if not is_pdf:
            issues.append("PDF file header invalid.")
        mb = _re.search(rb"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]", raw)
        if mb:
            x0, y0, x1, y1 = (float(mb.group(i)) for i in (1, 2, 3, 4))
            w_mm = abs(x1 - x0) * 25.4 / 72.0
            h_mm = abs(y1 - y0) * 25.4 / 72.0
            details["actual_width_mm"] = round(w_mm, 2)
            details["actual_height_mm"] = round(h_mm, 2)
            ok_dim = abs(w_mm - expected_width_mm) <= 0.5 and abs(h_mm - expected_height_mm) <= 0.5
            checks.append({"name": "physical_size", "passed": ok_dim, "detail": f"{w_mm:.2f} × {h_mm:.2f} mm (exp {expected_width_mm:.1f} × {expected_height_mm:.1f})"})
            if not ok_dim:
                issues.append(f"PDF size {w_mm:.2f}×{h_mm:.2f} mm differs from {expected_width_mm:.1f}×{expected_height_mm:.1f} mm.")
        else:
            checks.append({"name": "physical_size", "passed": False, "detail": "/MediaBox missing"})
            issues.append("PDF /MediaBox not found.")
        has_type3 = b"/Subtype /Type3" in raw or b"/Subtype/Type3" in raw
        checks.append({"name": "no_type3_fonts", "passed": not has_type3, "detail": "TrueType/Type42 clean" if not has_type3 else "Type3 font detected"})
        if has_type3:
            issues.append("PDF contains non-editable Type 3 fonts.")

    elif fmt_l == "svg":
        text = p.read_text(encoding="utf-8", errors="replace")
        try:
            root = _ET.fromstring(text)
            def _to_mm(val: str) -> float | None:
                s = val.strip()
                if s.endswith("pt"):
                    return float(s[:-2]) * 25.4 / 72.0
                if s.endswith("mm"):
                    return float(s[:-2])
                if s.endswith("in"):
                    return float(s[:-2]) * 25.4
                if s.endswith("px"):
                    return float(s[:-2]) * 25.4 / 96.0
                return None
            w_mm = _to_mm(root.attrib.get("width", ""))
            h_mm = _to_mm(root.attrib.get("height", ""))
            if w_mm is not None and h_mm is not None:
                details["actual_width_mm"] = round(w_mm, 2)
                details["actual_height_mm"] = round(h_mm, 2)
                ok_dim = abs(w_mm - expected_width_mm) <= 0.5 and abs(h_mm - expected_height_mm) <= 0.5
                checks.append({"name": "physical_size", "passed": ok_dim, "detail": f"{w_mm:.2f} × {h_mm:.2f} mm (exp {expected_width_mm:.1f} × {expected_height_mm:.1f})"})
                if not ok_dim:
                    issues.append(f"SVG size {w_mm:.2f}×{h_mm:.2f} mm differs from {expected_width_mm:.1f}×{expected_height_mm:.1f} mm.")
            else:
                checks.append({"name": "physical_size", "passed": False, "detail": "missing width/height units"})
                issues.append("SVG width/height units could not be parsed.")
            has_text = "<text" in text
            details["editable_text"] = has_text
            checks.append({"name": "editable_text", "passed": has_text, "detail": "editable <text> nodes present" if has_text else "no <text> nodes found"})
            if not has_text:
                issues.append("SVG contains no editable <text> nodes.")
        except Exception as exc:
            checks.append({"name": "svg_xml", "passed": False, "detail": str(exc)})
            issues.append(f"SVG XML parse failed: {exc}")

    elif fmt_l == "eps":
        raw = p.read_bytes()
        is_eps = raw.startswith(b"%!PS-Adobe")
        checks.append({"name": "eps_header", "passed": is_eps, "detail": "valid %!PS-Adobe" if is_eps else "bad EPS header"})
        if not is_eps:
            issues.append("EPS file header invalid.")
        bb = _re.search(rb"%%BoundingBox:\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)", raw)
        if bb:
            x0, y0, x1, y1 = (float(bb.group(i)) for i in (1, 2, 3, 4))
            w_mm = abs(x1 - x0) * 25.4 / 72.0
            h_mm = abs(y1 - y0) * 25.4 / 72.0
            details["actual_width_mm"] = round(w_mm, 2)
            details["actual_height_mm"] = round(h_mm, 2)
            ok_dim = abs(w_mm - expected_width_mm) <= 0.8 and abs(h_mm - expected_height_mm) <= 0.8
            checks.append({"name": "physical_size", "passed": ok_dim, "detail": f"{w_mm:.2f} × {h_mm:.2f} mm (exp {expected_width_mm:.1f} × {expected_height_mm:.1f})"})
            if not ok_dim:
                issues.append(f"EPS size {w_mm:.2f}×{h_mm:.2f} mm differs from {expected_width_mm:.1f}×{expected_height_mm:.1f} mm.")
        else:
            checks.append({"name": "physical_size", "passed": False, "detail": "%%BoundingBox missing"})
            issues.append("EPS %%BoundingBox not found.")
        has_type3 = b"/FontType 3" in raw
        checks.append({"name": "no_type3_fonts", "passed": not has_type3, "detail": "Type42/vector clean" if not has_type3 else "Type3 font detected"})
        if has_type3:
            issues.append("EPS contains Type 3 fonts.")

    elif fmt_l in ("png", "tiff"):
        with Image.open(p) as im:
            dpi_x, dpi_y = im.info.get("dpi", (0, 0))
            dpi_xf, dpi_yf = float(dpi_x), float(dpi_y)
            details["actual_width_px"] = int(im.width)
            details["actual_height_px"] = int(im.height)
            details["actual_dpi"] = [round(dpi_xf, 2), round(dpi_yf, 2)]
            if expected_dpi is not None:
                ok_dpi = abs(dpi_xf - expected_dpi) <= 2.0 and abs(dpi_yf - expected_dpi) <= 2.0
                checks.append({"name": "embedded_dpi", "passed": ok_dpi, "detail": f"{dpi_xf:.1f} × {dpi_yf:.1f} dpi (exp {expected_dpi})"})
                if not ok_dpi:
                    issues.append(f"Embedded DPI {dpi_xf:.1f}×{dpi_yf:.1f} differs from {expected_dpi}.")
                exp_w_px = round(expected_width_mm / 25.4 * expected_dpi)
                exp_h_px = round(expected_height_mm / 25.4 * expected_dpi)
                ok_px = abs(im.width - exp_w_px) <= 2 and abs(im.height - exp_h_px) <= 2
                checks.append({"name": "pixel_dimensions", "passed": ok_px, "detail": f"{im.width} × {im.height} px (exp {exp_w_px} × {exp_h_px})"})
                if not ok_px:
                    issues.append(f"Pixel size {im.width}×{im.height} differs from {exp_w_px}×{exp_h_px}.")
            if dpi_xf and dpi_yf:
                details["actual_width_mm"] = round(im.width / dpi_xf * 25.4, 2)
                details["actual_height_mm"] = round(im.height / dpi_yf * 25.4, 2)
            arr = np.asarray(im)
            non_blank = float(np.std(arr)) > 1.0
            checks.append({"name": "non_blank", "passed": non_blank, "detail": f"std={float(np.std(arr)):.2f}"})
            if not non_blank:
                issues.append("Exported raster image appears blank.")
    else:
        checks.append({"name": "format", "passed": False, "detail": f"unsupported format '{fmt_l}'"})
        issues.append(f"Unsupported format '{fmt_l}'.")

    return {
        "verified": not issues,
        "format": fmt_l,
        "issues": issues,
        "checks": checks,
        "details": details,
    }


def _color_distance_rgb(hex_a: str, hex_b: str) -> float:
    ra, ga, ba = hex_to_rgb(hex_a)
    rb, gb, bb = hex_to_rgb(hex_b)
    return math.sqrt((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2)


def inspect_rendered_figure(
    fig: Any,
    preset: PlotPreset,
    *,
    report: PlotReport | None = None,
    palette: list[str] | None = None,
    has_redundant_shapes: bool = True,
) -> dict[str, Any]:
    """Run S10.3 6-dimension Scientific Figure Audit on a headless Figure.

    IMPORTANT: Never pass a Qt-owned `FigureCanvasQTAgg.figure` here; create a
    fresh headless `Figure` and let this helper attach `FigureCanvasAgg`.
    """
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    if fig.canvas is None or not hasattr(fig.canvas, "get_renderer"):
        FigureCanvasAgg(fig)
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    fig_bb = fig.bbox

    # 1. Typography check
    font_sizes: list[float] = []
    tiny_labels: list[str] = []
    all_texts: list[tuple[str, Any]] = []
    for ax in fig.axes:
        if not ax.get_visible():
            continue
        if ax.axison:
            for role_lbl, t_obj in (("title", ax.title), ("xlabel", ax.xaxis.label), ("ylabel", ax.yaxis.label)):
                if t_obj.get_visible() and t_obj.get_text().strip():
                    all_texts.append((role_lbl, t_obj))
            x_lo_a, x_hi_a = sorted((float(v) for v in ax.get_xlim()))
            y_lo_a, y_hi_a = sorted((float(v) for v in ax.get_ylim()))
            if ax.get_xscale() == "log" and x_lo_a > 0:
                x_min_ok, x_max_ok = x_lo_a * 0.999, x_hi_a * 1.001
            else:
                x_eps = max((x_hi_a - x_lo_a) * 1e-4, 1e-9)
                x_min_ok, x_max_ok = x_lo_a - x_eps, x_hi_a + x_eps
            if ax.get_yscale() == "log" and y_lo_a > 0:
                y_min_ok, y_max_ok = y_lo_a * 0.999, y_hi_a * 1.001
            else:
                y_eps = max((y_hi_a - y_lo_a) * 1e-4, 1e-9)
                y_min_ok, y_max_ok = y_lo_a - y_eps, y_hi_a + y_eps
            for pos, t_obj in zip(ax.get_xticks(), ax.get_xticklabels()):
                if x_min_ok <= float(pos) <= x_max_ok and t_obj.get_visible() and t_obj.get_text().strip():
                    all_texts.append(("xtick", t_obj))
            for pos, t_obj in zip(ax.get_yticks(), ax.get_yticklabels()):
                if y_min_ok <= float(pos) <= y_max_ok and t_obj.get_visible() and t_obj.get_text().strip():
                    all_texts.append(("ytick", t_obj))
        for t_obj in ax.texts:
            if t_obj.get_visible() and t_obj.get_text().strip():
                all_texts.append(("annotation", t_obj))
        leg = ax.get_legend()
        if leg is not None and leg.get_visible():
            for t_obj in leg.get_texts():
                if t_obj.get_visible() and t_obj.get_text().strip():
                    all_texts.append(("legend", t_obj))

    for role_lbl, t_obj in all_texts:
        fs = float(t_obj.get_fontsize())
        font_sizes.append(fs)
        if fs < preset.min_font_pt - 1e-6:
            tiny_labels.append(f"{role_lbl}: '{t_obj.get_text().strip()[:24]}' ({fs:.1f} pt < {preset.min_font_pt:.1f} pt)")
    min_pt = min(font_sizes) if font_sizes else preset.label_pt
    max_pt = max(font_sizes) if font_sizes else preset.label_pt
    typo_passed = not tiny_labels

    # 2. Stroke weights check
    stroke_widths: list[float] = []
    thin_items: list[str] = []
    for ax in fig.axes:
        if not ax.get_visible():
            continue
        for sp_name, sp in ax.spines.items():
            if sp.get_visible():
                lw = float(sp.get_linewidth())
                stroke_widths.append(lw)
                if lw < preset.min_line_pt - 1e-6:
                    thin_items.append(f"spine.{sp_name} ({lw:.2f} pt)")
        for ln in ax.lines:
            if ln.get_visible() and ln.get_linestyle() not in ("None", "none", ""):
                lw = float(ln.get_linewidth())
                if lw > 0:
                    stroke_widths.append(lw)
                    if lw < preset.min_line_pt - 1e-6:
                        thin_items.append(f"line ({lw:.2f} pt)")
        for col in ax.collections:
            if not col.get_visible():
                continue
            try:
                lws = col.get_linewidths()
            except Exception:
                continue
            for lw_v in lws:
                lw = float(lw_v)
                if lw > 0:
                    stroke_widths.append(lw)
                    if lw < preset.min_line_pt - 1e-6:
                        thin_items.append(f"marker ({lw:.2f} pt)")
                        break
    min_lw = min(stroke_widths) if stroke_widths else preset.spine_lw
    max_lw = max(stroke_widths) if stroke_widths else preset.spine_lw
    stroke_passed = not thin_items

    # 3. Geometry: clipping outside canvas & tick/annotation overlaps
    clipped: list[str] = []
    overlaps: list[str] = []
    pad_tol = 3.0  # px tolerance for anti-aliased edge
    for role_lbl, t_obj in all_texts:
        try:
            bb = t_obj.get_window_extent(renderer=renderer)
        except Exception:
            continue
        if bb.width <= 0 or bb.height <= 0:
            continue
        if (bb.x0 < fig_bb.x0 - pad_tol) or (bb.y0 < fig_bb.y0 - pad_tol) or (bb.x1 > fig_bb.x1 + pad_tol) or (bb.y1 > fig_bb.y1 + pad_tol):
            clipped.append(f"{role_lbl}: '{t_obj.get_text().strip()[:28]}'")

    def _check_group_overlaps(group_name: str, objs: list[Any]) -> None:
        bbs: list[tuple[str, Bbox]] = []
        for obj in objs:
            if not obj.get_visible() or not obj.get_text().strip():
                continue
            try:
                bb = obj.get_window_extent(renderer=renderer)
            except Exception:
                continue
            if bb.width > 4 and bb.height > 4:
                shrunk = Bbox.from_extents(bb.x0 + 1.5, bb.y0 + 1.5, bb.x1 - 1.5, bb.y1 - 1.5)
                if shrunk.width > 0 and shrunk.height > 0:
                    bbs.append((obj.get_text().strip().replace("\n", " ")[:18], shrunk))
        for i in range(len(bbs)):
            for j in range(i + 1, len(bbs)):
                if bbs[i][1].overlaps(bbs[j][1]):
                    overlaps.append(f"{group_name}: '{bbs[i][0]}' ↔ '{bbs[j][0]}'")

    for ax_i, ax in enumerate(fig.axes):
        if not ax.get_visible():
            continue
        pfx = f"panel{ax_i + 1} " if len(fig.axes) > 1 else ""
        if ax.axison:
            _check_group_overlaps(f"{pfx}xtick", list(ax.get_xticklabels()))
            _check_group_overlaps(f"{pfx}ytick", list(ax.get_yticklabels()))
        _check_group_overlaps(f"{pfx}annot", [t for t in ax.texts if t.get_visible()])
    geom_passed = (not clipped) and (not overlaps)

    # 4. Whitespace balance (axes frame coverage vs figure canvas)
    fig_area = max(float(fig_bb.width * fig_bb.height), 1.0)
    axes_area = 0.0
    for ax in fig.axes:
        if ax.get_visible():
            p = ax.get_position()
            axes_area += float(p.width * p.height) * fig_area
    data_frame_ratio = min(1.0, axes_area / fig_area)
    outer_margin_pct = max(0.0, (1.0 - data_frame_ratio) * 100.0)
    is_square_aspect = any(
        ax.get_visible() and str(ax.get_aspect()) in ("equal", "1.0")
        for ax in fig.axes
    )
    ws_floor = 0.22 if is_square_aspect else 0.28
    ws_passed = data_frame_ratio >= ws_floor

    # 5. Accessibility (background contrast + deuteranopia / grayscale separation)
    active_pal = list(palette or DEFAULT_PALETTE)[:4]
    bg_contrasts = [contrast_ratio_hex(c, "#FFFFFF") for c in active_pal]
    min_bg_contrast = min(bg_contrasts) if bg_contrasts else 21.0
    min_cvd_dist = 999.0
    min_gray_dist = 999.0
    for i in range(len(active_pal)):
        for j in range(i + 1, len(active_pal)):
            min_cvd_dist = min(min_cvd_dist, _color_distance_rgb(simulate_deuteranopia_hex(active_pal[i]), simulate_deuteranopia_hex(active_pal[j])))
            min_gray_dist = min(min_gray_dist, _color_distance_rgb(simulate_grayscale_hex(active_pal[i]), simulate_grayscale_hex(active_pal[j])))
    if min_cvd_dist == 999.0:
        min_cvd_dist = 1.0
    if min_gray_dist == 999.0:
        min_gray_dist = 1.0
    cvd_safe = (min_cvd_dist >= 0.14) or has_redundant_shapes
    gray_safe = (min_gray_dist >= 0.08) or has_redundant_shapes
    acc_passed = cvd_safe and gray_safe and (min_bg_contrast >= 2.1 or has_redundant_shapes)

    # 6. Statistical honesty & unit labeling
    generic_names = {"value", "val", "y", "123", "col_1", "col_2", "col_3", "response"}
    unit_issues: list[str] = []
    for ax in fig.axes:
        if not ax.get_visible():
            continue
        yl = ax.get_ylabel().strip()
        if yl and yl.lower() in generic_names:
            unit_issues.append(f"Generic Y-axis label '{yl}' lacks variable name/units.")
    stat_warns = list(report.warnings) if report else []
    stat_blocks = list(report.blocking_issues) if report else []
    stat_passed = (not stat_blocks) and (not unit_issues)

    checks = [
        {
            "id": "typography",
            "label": "Typography",
            "status": "pass" if typo_passed else "fail",
            "detail": f"{min_pt:.1f}–{max_pt:.1f} pt (min {preset.min_font_pt:.1f} pt)" + (f"; {len(tiny_labels)} below floor" if tiny_labels else ""),
        },
        {
            "id": "strokes",
            "label": "Line & marker strokes",
            "status": "pass" if stroke_passed else "fail",
            "detail": f"{min_lw:.2f}–{max_lw:.2f} pt (min {preset.min_line_pt:.2f} pt)" + (f"; {len(thin_items)} too thin" if thin_items else ""),
        },
        {
            "id": "geometry",
            "label": "Clipping & overlaps",
            "status": "pass" if geom_passed else "fail",
            "detail": (
                "No clipped or overlapping labels"
                if geom_passed
                else f"clipped={len(clipped)}, overlaps={len(overlaps)}"
            ),
        },
        {
            "id": "whitespace",
            "label": "Whitespace balance",
            "status": "pass" if ws_passed else "warning",
            "detail": f"Plot frame covers {data_frame_ratio * 100:.0f}% of canvas (margins {outer_margin_pct:.0f}%)",
        },
        {
            "id": "accessibility",
            "label": "CVD & grayscale contrast",
            "status": "pass" if acc_passed else "warning",
            "detail": f"bg contrast ≥ {min_bg_contrast:.1f}:1, CVD Δ={min_cvd_dist:.2f}, gray Δ={min_gray_dist:.2f}"
            + (" (redundant shapes/linestyles)" if has_redundant_shapes else ""),
        },
        {
            "id": "statistical_honesty",
            "label": "Statistical honesty & units",
            "status": "fail" if stat_blocks else ("warning" if (stat_warns or unit_issues) else "pass"),
            "detail": (
                "; ".join(stat_blocks + unit_issues + stat_warns[:2])
                if (stat_blocks or unit_issues or stat_warns)
                else "Clean labeling and statistical provenance"
            ),
        },
    ]

    statuses = [c["status"] for c in checks]
    overall = "fail" if "fail" in statuses else ("warning" if "warning" in statuses else "pass")
    return {
        "overall_status": overall,
        "preset": preset.key,
        "width_mm": preset.width_mm,
        "height_mm": preset.height_mm,
        "checks": checks,
        "typography": {"min_pt": round(min_pt, 2), "max_pt": round(max_pt, 2), "floor_pt": preset.min_font_pt, "violations": tiny_labels, "passed": typo_passed},
        "strokes": {"min_lw_pt": round(min_lw, 3), "max_lw_pt": round(max_lw, 3), "floor_lw_pt": preset.min_line_pt, "violations": thin_items, "passed": stroke_passed},
        "geometry": {"clipped_labels": clipped, "overlapping_pairs": overlaps, "passed": geom_passed},
        "whitespace": {"data_frame_ratio": round(data_frame_ratio, 3), "outer_margin_pct": round(outer_margin_pct, 1), "passed": ws_passed},
        "accessibility": {"min_bg_contrast": round(min_bg_contrast, 2), "min_cvd_dist": round(min_cvd_dist, 3), "min_gray_dist": round(min_gray_dist, 3), "cvd_safe": cvd_safe, "grayscale_safe": gray_safe, "has_redundant_shapes": has_redundant_shapes, "passed": acc_passed},
        "statistical_honesty": {"blocking_issues": stat_blocks, "warnings": stat_warns, "unit_issues": unit_issues, "passed": stat_passed},
    }


def audit_figure_quality(
    title: str,
    cols: list[ColumnMeta],
    rows: list[list[Any]],
    ptype: str = "grouped_scatter",
    style: dict[str, Any] | None = None,
    verified_fit: dict[str, Any] | None = None,
    stat_brackets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Render onto a fresh headless Figure and execute the full S10.3 Scientific Figure Audit."""
    from matplotlib.figure import Figure

    clean_style = dict(style or {})
    clean_style.pop("proofing", None)
    preset = _apply_element_overrides(_resolve_preset(clean_style), clean_style)
    raw_pal = list(clean_style.get("palette") or (JOURNAL_SUPERPLOT_PALETTE if (ptype == "superplot" and preset.key in JOURNAL_PRESET_KEYS) else DEFAULT_PALETTE))
    has_redundant = ptype in ("superplot", "paired", "xy", "xy_line", "grouped_scatter", "distribution", "bar_points", "kinetic_trace", "spark_rate", "bland_altman", "poincare", "restitution") or preset.bw_linestyles

    with mpl.rc_context(JOURNAL_RC):
        fig = Figure(
            figsize=(preset.width_mm * MM, preset.height_mm * MM),
            dpi=150,
            facecolor="#ffffff",
            layout="constrained",
        )
        ax = fig.add_subplot(111)
        report = render_plot_to_axes(
            ax,
            title,
            cols,
            rows,
            ptype,
            style=clean_style,
            verified_fit=verified_fit,
            stat_brackets=stat_brackets,
        )
        audit = inspect_rendered_figure(fig, preset, report=report, palette=raw_pal, has_redundant_shapes=has_redundant)
    audit["plot_type"] = ptype
    audit["report_status"] = report.status
    return audit


def audit_layout_quality(
    grid: tuple[int, int],
    panels: list[dict[str, Any] | None],
    *,
    panel_case: str = "auto",
    layout_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render a multi-panel layout onto a fresh headless Figure and run S10.3 QC audit."""
    from matplotlib.figure import Figure

    opts = dict(layout_options or {})
    w_mm, h_mm = layout_dimensions_mm(grid, layout_options=opts)
    sp_key = str(opts.get("style_preset", "") or "").strip()
    sp_key = _PRESET_ALIASES.get(sp_key, sp_key)
    ref_preset = PLOT_PRESETS.get(sp_key) if sp_key in PLOT_PRESETS else None
    with mpl.rc_context(JOURNAL_RC):
        fig = Figure(figsize=(w_mm * MM, h_mm * MM), dpi=150, facecolor="#ffffff", layout="constrained")
        reports, blocking, warnings = render_layout_figure(
            fig, grid, panels, proofing="none", panel_case=panel_case, layout_options=opts
        )
        merged_rep = PlotReport(
            status="blocked" if blocking else ("warning" if warnings else "ready"),
            blocking_issues=list(blocking),
            warnings=list(warnings),
        )
        lay_preset = PlotPreset(
            key="layout_composed",
            label="Layout",
            width_mm=w_mm,
            height_mm=h_mm,
            title_pt=ref_preset.title_pt if ref_preset else 8.8,
            label_pt=ref_preset.label_pt if ref_preset else 8.0,
            tick_pt=ref_preset.tick_pt if ref_preset else 7.2,
            legend_pt=ref_preset.legend_pt if ref_preset else 7.0,
            annot_pt=ref_preset.annot_pt if ref_preset else 7.0,
            spine_lw=ref_preset.spine_lw if ref_preset else 0.85,
            tick_lw=ref_preset.tick_lw if ref_preset else 0.80,
            data_lw=ref_preset.data_lw if ref_preset else 1.25,
            err_lw=ref_preset.err_lw if ref_preset else 0.95,
            mean_lw=ref_preset.mean_lw if ref_preset else 1.60,
            median_lw=ref_preset.median_lw if ref_preset else 1.70,
            pair_lw=ref_preset.pair_lw if ref_preset else 0.85,
            fit_lw=ref_preset.fit_lw if ref_preset else 1.45,
            max_ticks=ref_preset.max_ticks if ref_preset else 4,
            min_ticks=ref_preset.min_ticks if ref_preset else 3,
            target_trace_markers=8,
            mean_half_width=0.13,
            capsize=2.8,
            marker_size=ref_preset.marker_size if ref_preset else 24.0,
            default_grid=False,
            screen_dpi=150,
            min_font_pt=ref_preset.min_font_pt if ref_preset else 5.5,
            min_line_pt=ref_preset.min_line_pt if ref_preset else 0.25,
        )
        audit = inspect_rendered_figure(fig, lay_preset, report=merged_rep, palette=DEFAULT_PALETTE, has_redundant_shapes=True)
    audit["n_panels"] = len(reports)
    audit["panel_statuses"] = {lbl: rep.status for lbl, rep in reports}
    audit["layout_caption"] = build_layout_caption(grid, panels, reports, panel_case=panel_case, layout_options=opts)
    return audit


# ── Publication file export helper ───────────────────────────────────────────

def export_plot_figure(
    output_path: str | Path,
    fmt: str,
    title: str,
    cols: list[ColumnMeta],
    rows: list[list[Any]],
    ptype: str,
    style: dict[str, Any] | None = None,
    verified_fit: dict[str, Any] | None = None,
    stat_brackets: list[dict[str, Any]] | None = None,
    *,
    dpi: int | None = None,
) -> PlotReport:
    """Render onto a fresh publication-sized Figure and export SVG / PDF / EPS / TIFF / PNG.

    Never exports grayscale/CVD proofing overlays, never uses `bbox_inches='tight'`,
    refuses to write files when `PlotReport.is_exportable` is False, and attaches
    `export_verification` + `figure_audit` to `report.metadata`.
    """
    from matplotlib.figure import Figure

    export_style = dict(style or {})
    export_style.pop("proofing", None)
    preset = _apply_element_overrides(_resolve_preset(export_style), export_style)
    fmt_l = fmt.strip().lower()
    if fmt_l == "png":
        eff_dpi = int(dpi) if dpi is not None else 600
    elif fmt_l == "tiff":
        eff_dpi = int(dpi) if dpi is not None else 300
    else:
        eff_dpi = int(dpi) if dpi is not None else 300

    # Ensure TrueType PDF font embedding globally as well as inside context
    mpl.rcParams["pdf.fonttype"] = 42
    mpl.rcParams["ps.fonttype"] = 42
    mpl.rcParams["svg.fonttype"] = "none"

    with mpl.rc_context(JOURNAL_RC):
        fig = Figure(
            figsize=(preset.width_mm * MM, preset.height_mm * MM),
            dpi=eff_dpi,
            facecolor="#ffffff",
            layout="constrained",
        )
        ax = fig.add_subplot(111)
        report = render_plot_to_axes(
            ax,
            title,
            cols,
            rows,
            ptype,
            style=export_style,
            verified_fit=verified_fit,
            stat_brackets=stat_brackets,
        )
        if not report.is_exportable:
            return report

        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        # Ensure Arial-missing Unicode superscripts/subscripts render as mathtext on exported files
        ax.set_title(_sanitize_arial_text(ax.get_title()))
        ax.set_xlabel(_sanitize_arial_text(ax.get_xlabel()))
        ax.set_ylabel(_sanitize_arial_text(ax.get_ylabel()))
        raw_pal = list(export_style.get("palette") or (JOURNAL_SUPERPLOT_PALETTE if (ptype == "superplot" and preset.key in JOURNAL_PRESET_KEYS) else DEFAULT_PALETTE))
        audit = inspect_rendered_figure(fig, preset, report=report, palette=raw_pal, has_redundant_shapes=True)
        report.metadata["figure_audit"] = audit

        save_kwargs: dict[str, Any] = {
            "format": fmt_l,
            "dpi": eff_dpi if fmt_l in ("tiff", "png") else None,
            "facecolor": "#ffffff",
        }
        if fmt_l == "tiff":
            try:
                fig.savefig(out, pil_kwargs={"compression": "tiff_lzw"}, **save_kwargs)
            except Exception:
                fig.savefig(out, **save_kwargs)
        else:
            fig.savefig(out, **save_kwargs)

    report.metadata["export_verification"] = verify_exported_file(
        out,
        fmt_l,
        preset.width_mm,
        preset.height_mm,
        expected_dpi=eff_dpi if fmt_l in ("tiff", "png") else None,
    )
    return report


# ── S10.5 Publication Layout Composer & headless preview renderers ───────────

LAYOUT_TEMPLATES: dict[str, dict[str, Any]] = {
    "grid_2x2": {"label": "2 × 2 (Panels A–D, 175 mm)", "grid": (2, 2), "n_panels": 4, "slots": [(0, 1, 0, 1), (0, 1, 1, 2), (1, 2, 0, 1), (1, 2, 1, 2)]},
    "grid_1x2": {"label": "1 × 2 (Panels A–B, 175 mm)", "grid": (1, 2), "n_panels": 2, "slots": [(0, 1, 0, 1), (0, 1, 1, 2)]},
    "grid_2x1": {"label": "2 × 1 (Panels A–B, 85 mm)", "grid": (2, 1), "n_panels": 2, "slots": [(0, 1, 0, 1), (1, 2, 0, 1)]},
    "grid_1x3": {"label": "1 × 3 (Panels A–C, 183 mm)", "grid": (1, 3), "n_panels": 3, "slots": [(0, 1, 0, 1), (0, 1, 1, 2), (0, 1, 2, 3)]},
    "grid_3x1": {"label": "3 × 1 (Panels A–C, 90 mm)", "grid": (3, 1), "n_panels": 3, "slots": [(0, 1, 0, 1), (1, 2, 0, 1), (2, 3, 0, 1)]},
    "grid_2x3": {"label": "2 × 3 (Panels A–F, 183 mm)", "grid": (2, 3), "n_panels": 6, "slots": [(0, 1, 0, 1), (0, 1, 1, 2), (0, 1, 2, 3), (1, 2, 0, 1), (1, 2, 1, 2), (1, 2, 2, 3)]},
    "grid_3x2": {"label": "3 × 2 (Panels A–F, 175 mm)", "grid": (3, 2), "n_panels": 6, "slots": [(0, 1, 0, 1), (0, 1, 1, 2), (1, 2, 0, 1), (1, 2, 1, 2), (2, 3, 0, 1), (2, 3, 1, 2)]},
    "top_wide_bottom_2": {"label": "Top wide + Bottom 2 (A–C)", "grid": (2, 2), "n_panels": 3, "slots": [(0, 1, 0, 2), (1, 2, 0, 1), (1, 2, 1, 2)]},
    "left_tall_right_2": {"label": "Left tall + Right 2 (A–C)", "grid": (2, 2), "n_panels": 3, "slots": [(0, 2, 0, 1), (0, 1, 1, 2), (1, 2, 1, 2)]},
    "top_2_bottom_wide": {"label": "Top 2 + Bottom wide (A–C)", "grid": (2, 2), "n_panels": 3, "slots": [(0, 1, 0, 1), (0, 1, 1, 2), (1, 2, 0, 2)]},
}


def resolve_layout_template(grid: tuple[int, int], layout_options: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    opts = dict(layout_options or {})
    t_key = str(opts.get("template", "") or "").strip()
    if t_key in LAYOUT_TEMPLATES:
        return t_key, LAYOUT_TEMPLATES[t_key]
    nrows, ncols = int(grid[0]), int(grid[1])
    for k, meta in LAYOUT_TEMPLATES.items():
        if k.startswith("grid_") and meta["grid"] == (nrows, ncols):
            return k, meta
    # Generic fallback for arbitrary (nrows, ncols)
    slots = [(r, r + 1, c, c + 1) for r in range(nrows) for c in range(ncols)]
    return f"grid_{nrows}x{ncols}", {"label": f"{nrows} × {ncols}", "grid": (nrows, ncols), "n_panels": nrows * ncols, "slots": slots}


def layout_dimensions_mm(grid: tuple[int, int], layout_options: dict[str, Any] | None = None) -> tuple[float, float]:
    opts = dict(layout_options or {})
    if opts.get("width_mm") and opts.get("height_mm"):
        return float(opts["width_mm"]), float(opts["height_mm"])
    _t_key, t_meta = resolve_layout_template(grid, opts)
    nrows, ncols = int(t_meta["grid"][0]), int(t_meta["grid"][1])
    sp_key = str(opts.get("style_preset", "") or "").strip()
    sp_key = _PRESET_ALIASES.get(sp_key, sp_key)

    if sp_key == "nature_89mm":
        w = 183.0 if ncols >= 2 else 89.0
        h = 124.0 if nrows == 2 else (178.0 if nrows >= 3 else 68.0)
        return w, h
    if sp_key == "journal_90mm":
        w = 180.0 if ncols >= 2 else 90.0
        h = 126.0 if nrows == 2 else (182.0 if nrows >= 3 else 66.0)
        return w, h
    if sp_key == "legible_14_16pt":
        w = 265.0 if ncols == 2 else (360.0 if ncols >= 3 else 142.0)
        h = 186.0 if nrows == 2 else (268.0 if nrows >= 3 else 98.0)
        return w, h
    if sp_key == "slide_16x9":
        return 296.0, 166.5

    width_mm = 183.0 if ncols >= 3 else (175.0 if ncols >= 2 else 85.0)
    height_mm = 186.0 if nrows >= 3 else (132.0 if nrows >= 2 else 68.0)
    return width_mm, height_mm


def build_layout_caption(
    grid: tuple[int, int],
    panels: list[dict[str, Any] | None],
    reports: list[tuple[str, PlotReport]] | None = None,
    *,
    panel_case: str = "auto",
    layout_options: dict[str, Any] | None = None,
) -> str:
    """Assemble a concise composite multi-panel publication caption."""
    opts = dict(layout_options or {})
    w_mm, h_mm = layout_dimensions_mm(grid, layout_options=opts)
    _t_key, t_meta = resolve_layout_template(grid, opts)
    use_lower = (panel_case == "lower")
    if panel_case == "auto":
        sp_key = str(opts.get("style_preset", "") or "").strip()
        if sp_key and sp_key in PLOT_PRESETS and PLOT_PRESETS[sp_key].panel_letter_case == "lower":
            use_lower = True
        else:
            for src in panels:
                if src and _resolve_preset(src.get("style") or {}).panel_letter_case == "lower":
                    use_lower = True
                    break
    letters = ("a", "b", "c", "d", "e", "f", "g", "h", "i") if use_lower else ("A", "B", "C", "D", "E", "F", "G", "H", "I")
    rep_map = dict(reports or [])
    parts = [f"Figure ({int(round(w_mm))} × {int(round(h_mm))} mm)."]
    for i in range(int(t_meta["n_panels"])):
        src = panels[i] if i < len(panels) else None
        if not src:
            continue
        ltr = letters[i] if i < len(letters) else str(i + 1)
        st_use = dict(src.get("style") or {})
        if opts.get("style_preset") and opts["style_preset"] != "keep_panel":
            st_use["preset"] = opts["style_preset"]
        cap = build_figure_caption(
            src.get("title", f"Panel {ltr}"),
            src.get("cols") or [],
            src.get("rows") or [],
            src.get("ptype", "grouped_scatter"),
            style=st_use,
            verified_fit=src.get("verified_fit"),
            report=rep_map.get(ltr),
        )
        # Drop duplicate trailing 'Layout size: ...' from sub-panel caption
        idx_sz = cap.rfind(" Layout size:")
        if idx_sz > 0:
            cap = cap[:idx_sz]
        parts.append(f"({ltr}) {cap}")
    return " ".join(parts)


def render_layout_figure(
    fig: Any,
    grid: tuple[int, int],
    panels: list[dict[str, Any] | None],
    *,
    proofing: str = "none",
    panel_case: str = "auto",
    layout_options: dict[str, Any] | None = None,
) -> tuple[list[tuple[str, PlotReport]], list[str], list[str]]:
    """Render panels A–I / a–i onto `fig` using standard or asymmetric GridSpec templates."""
    fig.clear()
    opts = dict(layout_options or {})
    _t_key, t_meta = resolve_layout_template(grid, opts)
    nrows, ncols = int(t_meta["grid"][0]), int(t_meta["grid"][1])
    slots: list[tuple[int, int, int, int]] = list(t_meta["slots"])

    sp_opt = str(opts.get("style_preset", "") or "").strip()
    sp_opt = _PRESET_ALIASES.get(sp_opt, sp_opt)
    use_lower = (panel_case == "lower")
    if panel_case == "auto":
        if sp_opt in PLOT_PRESETS and PLOT_PRESETS[sp_opt].panel_letter_case == "lower":
            use_lower = True
        else:
            for src in panels:
                if src and _resolve_preset(src.get("style") or {}).panel_letter_case == "lower":
                    use_lower = True
                    break
    letters = ("a", "b", "c", "d", "e", "f", "g", "h", "i") if use_lower else ("A", "B", "C", "D", "E", "F", "G", "H", "I")
    ref_p = PLOT_PRESETS.get(sp_opt) if sp_opt in PLOT_PRESETS else None
    letter_pt = float(ref_p.panel_letter_pt) if ref_p else 8.0

    gs_kwargs: dict[str, Any] = {}
    if opts.get("col_ratios") and len(opts["col_ratios"]) == ncols:
        gs_kwargs["width_ratios"] = [float(x) for x in opts["col_ratios"]]
    if opts.get("row_ratios") and len(opts["row_ratios"]) == nrows:
        gs_kwargs["height_ratios"] = [float(x) for x in opts["row_ratios"]]
    gs = fig.add_gridspec(nrows, ncols, **gs_kwargs)

    reports: list[tuple[str, PlotReport]] = []
    blocking: list[str] = []
    warnings: list[str] = []
    hide_titles = bool(opts.get("hide_panel_titles", False))

    for i, (r0, r1, c0, c1) in enumerate(slots):
        src = panels[i] if i < len(panels) else None
        ltr = letters[i] if i < len(letters) else str(i + 1)
        ax = fig.add_subplot(gs[r0:r1, c0:c1])
        ax.annotate(
            ltr,
            xy=(0.0, 1.0),
            xycoords="axes fraction",
            xytext=(-12, 6),
            textcoords="offset points",
            fontsize=letter_pt,
            fontweight="bold",
            color=INK_DARK,
            va="bottom",
            ha="left",
            annotation_clip=False,
        )
        if src is None:
            ax.axis("off")
            ax.text(0.5, 0.5, f"Panel {ltr} (empty)", ha="center", va="center", color="#94a3b8", fontsize=max(8.0, letter_pt * 0.85))
            continue
        if src.get("has_error"):
            blocking.append(f"Panel '{src['title']}' has an errored analysis.")
        if src.get("is_stale"):
            blocking.append(f"Panel '{src['title']}' is STALE — re-run before exporting layout.")
        merged_style = dict(src.get("style") or {})
        if sp_opt == "keep_panel":
            pass
        elif sp_opt and sp_opt in PLOT_PRESETS:
            merged_style["preset"] = sp_opt
            merged_style.pop("compact", None)
        else:
            merged_style["preset"] = "compact_85mm"
            merged_style["compact"] = True
        if hide_titles:
            merged_style["show_title"] = False
        if proofing and proofing != "none":
            merged_style["proofing"] = proofing
        else:
            merged_style.pop("proofing", None)
        rep = render_plot_to_axes(
            ax,
            src["title"],
            src["cols"],
            src["rows"],
            src.get("ptype", "grouped_scatter"),
            style=merged_style,
            verified_fit=src.get("verified_fit"),
            stat_brackets=src.get("stat_brackets"),
        )
        reports.append((ltr, rep))
        for bi in rep.blocking_issues:
            blocking.append(f"Panel {ltr}: {bi}")
        for w in rep.warnings:
            warnings.append(f"Panel {ltr}: {w}")
    return reports, blocking, warnings


def export_layout_figure(
    output_path: str | Path,
    fmt: str,
    grid: tuple[int, int],
    panels: list[dict[str, Any] | None],
    *,
    dpi: int | None = None,
    panel_case: str = "auto",
    layout_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Headless publication export for multi-panel layouts. Raises ExportBlockedError if blocked."""
    from matplotlib.figure import Figure
    from biostat_studio.core.models import ExportBlockedError

    opts = dict(layout_options or {})
    w_mm, h_mm = layout_dimensions_mm(grid, layout_options=opts)
    fmt_l = fmt.strip().lower()
    eff_dpi = int(dpi) if dpi is not None else (600 if fmt_l == "png" else 300)

    with mpl.rc_context(JOURNAL_RC):
        out_fig = Figure(figsize=(w_mm * MM, h_mm * MM), dpi=eff_dpi, facecolor="#ffffff", layout="constrained")
        reports, blocking, warnings = render_layout_figure(
            out_fig, grid, panels, proofing="none", panel_case=panel_case, layout_options=opts
        )
        if blocking:
            raise ExportBlockedError(" | ".join(blocking))
        if not any(p is not None for p in panels):
            raise ExportBlockedError("Cannot export empty layout: assign at least one panel.")
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        save_kwargs: dict[str, Any] = {
            "format": fmt_l,
            "dpi": eff_dpi if fmt_l in ("tiff", "png") else None,
            "facecolor": "#ffffff",
        }
        if fmt_l == "tiff":
            try:
                out_fig.savefig(target, pil_kwargs={"compression": "tiff_lzw"}, **save_kwargs)
            except Exception:
                out_fig.savefig(target, **save_kwargs)
        else:
            out_fig.savefig(target, **save_kwargs)

    verification = verify_exported_file(
        target,
        fmt_l,
        w_mm,
        h_mm,
        expected_dpi=eff_dpi if fmt_l in ("tiff", "png") else None,
    )
    audit = audit_layout_quality(grid, panels, panel_case=panel_case, layout_options=opts)
    return {
        "output_path": str(target.resolve()),
        "format": fmt_l,
        "width_mm": w_mm,
        "height_mm": h_mm,
        "dpi": eff_dpi if fmt_l in ("tiff", "png") else None,
        "n_panels": len(reports),
        "warnings": warnings,
        "panel_statuses": {lbl: rep.status for lbl, rep in reports},
        "layout_caption": audit.get("layout_caption", ""),
        "export_verification": verification,
        "figure_audit": audit,
    }


def render_graph_preview_png(
    title: str,
    cols: list[ColumnMeta],
    rows: list[list[Any]],
    ptype: str,
    style: dict[str, Any] | None = None,
    verified_fit: dict[str, Any] | None = None,
    stat_brackets: list[dict[str, Any]] | None = None,
    *,
    dpi: int = 180,
    proofing: str = "none",
) -> tuple[bytes, int, int, PlotReport]:
    """Render a single graph into in-memory PNG bytes for MCP / headless visual inspection."""
    import io
    from matplotlib.figure import Figure
    from PIL import Image

    preview_style = dict(style or {})
    if proofing and proofing != "none":
        preview_style["proofing"] = proofing
    preset = _apply_element_overrides(_resolve_preset(preview_style), preview_style)
    with mpl.rc_context(JOURNAL_RC):
        fig = Figure(figsize=(preset.width_mm * MM, preset.height_mm * MM), dpi=dpi, facecolor="#ffffff", layout="constrained")
        ax = fig.add_subplot(111)
        report = render_plot_to_axes(
            ax,
            title,
            cols,
            rows,
            ptype,
            style=preview_style,
            verified_fit=verified_fit,
            stat_brackets=stat_brackets,
        )
        raw_pal = list(preview_style.get("palette") or (JOURNAL_SUPERPLOT_PALETTE if (ptype == "superplot" and preset.key in JOURNAL_PRESET_KEYS) else DEFAULT_PALETTE))
        report.metadata["figure_audit"] = inspect_rendered_figure(fig, preset, report=report, palette=raw_pal, has_redundant_shapes=True)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, facecolor="#ffffff")
    png_bytes = buf.getvalue()
    with Image.open(io.BytesIO(png_bytes)) as im:
        w, h = im.size
    return png_bytes, w, h, report


def render_layout_preview_png(
    grid: tuple[int, int],
    panels: list[dict[str, Any] | None],
    *,
    dpi: int = 160,
    proofing: str = "none",
    panel_case: str = "auto",
    layout_options: dict[str, Any] | None = None,
) -> tuple[bytes, int, int, list[str], list[str]]:
    """Render a multi-panel layout into in-memory PNG bytes for MCP / headless visual inspection."""
    import io
    from matplotlib.figure import Figure
    from PIL import Image

    opts = dict(layout_options or {})
    w_mm, h_mm = layout_dimensions_mm(grid, layout_options=opts)
    with mpl.rc_context(JOURNAL_RC):
        fig = Figure(figsize=(w_mm * MM, h_mm * MM), dpi=dpi, facecolor="#ffffff", layout="constrained")
        _reports, blocking, warnings = render_layout_figure(
            fig, grid, panels, proofing=proofing, panel_case=panel_case, layout_options=opts
        )
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, facecolor="#ffffff")
    png_bytes = buf.getvalue()
    with Image.open(io.BytesIO(png_bytes)) as im:
        w, h = im.size
    return png_bytes, w, h, blocking, warnings
