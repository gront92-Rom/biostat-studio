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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import matplotlib as mpl
import numpy as np
import pandas as pd
from matplotlib.colors import to_rgba
from matplotlib.lines import Line2D
from matplotlib.ticker import LogLocator, MaxNLocator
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


PLOT_PRESETS: dict[str, PlotPreset] = {
    "journal_90mm": PlotPreset(
        key="journal_90mm",
        label="Journal 90 × 62 mm",
        width_mm=90.0,
        height_mm=62.0,
        title_pt=8.0,
        label_pt=7.0,
        tick_pt=7.0,
        legend_pt=6.0,
        annot_pt=6.5,
        spine_lw=0.6,
        tick_lw=0.6,
        data_lw=1.0,
        err_lw=0.8,
        mean_lw=1.0,
        median_lw=1.1,
        pair_lw=0.6,
        fit_lw=1.1,
        max_ticks=6,
        min_ticks=4,
        target_trace_markers=8,
        mean_half_width=0.10,
        capsize=2.0,
        marker_size=38.0,
        default_grid=False,
        screen_dpi=150,
    ),
    "journal_120mm": PlotPreset(
        key="journal_120mm",
        label="Journal 120 × 78 mm (1.5-col)",
        width_mm=120.0,
        height_mm=78.0,
        title_pt=8.5,
        label_pt=7.0,
        tick_pt=7.0,
        legend_pt=6.5,
        annot_pt=6.5,
        spine_lw=0.6,
        tick_lw=0.6,
        data_lw=1.1,
        err_lw=0.8,
        mean_lw=1.0,
        median_lw=1.1,
        pair_lw=0.6,
        fit_lw=1.2,
        max_ticks=6,
        min_ticks=4,
        target_trace_markers=10,
        mean_half_width=0.11,
        capsize=2.2,
        marker_size=40.0,
        default_grid=False,
        screen_dpi=135,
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
    if linked_result is not None and linked_result.method_id in (
        "nonlinear_regression",
        "dose_response",
        "correlation",
    ):
        return "xy"
    if table_type == TableType.XY:
        return "xy"
    if detect_pseudoreplication(scols, srows).is_detected:
        return "superplot"
    if linked_result is not None and linked_result.method_id in (
        "ttest_paired",
        "wilcoxon_signed_rank",
    ):
        return "paired"
    return "grouped_scatter"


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


def _format_axis_label(col_name: str, override: str, unit: str, ptype: str = "") -> str:
    base = override.strip() if override.strip() else col_name.strip()
    u = unit.strip()
    if not override.strip():
        if base == "Dose_or_Time":
            base = "Time" if ptype == "xy_line" else "Dose / Time"
        else:
            if u and base.lower().endswith(f"_{u.lower()}"):
                base = base[: -(len(u) + 1)]
            base = base.replace("_", " ")
    if u and base and f"({u})" not in base and f"[{u}]" not in base:
        return f"{base} ({u})"
    return base


def _resolve_preset(style: dict[str, Any]) -> PlotPreset:
    key = str(style.get("preset", "") or "").strip()
    if key in PLOT_PRESETS:
        return PLOT_PRESETS[key]
    if style.get("compact"):
        return PLOT_PRESETS["compact_85mm"]
    return PLOT_PRESETS["standard"]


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
    clean_notes = [n.strip() for n in notes if n and n.strip()]
    if clean_notes:
        joined = " | ".join(clean_notes)
        full = f"{label_text}\n{joined}" if label_text else joined
        # When footnote is bundled into xlabel, use annot_pt (strictly 7.0-7.8 pt) so it fits 85mm cleanly
        ax.set_xlabel(full, fontsize=preset.annot_pt, color=INK_DARK, labelpad=3.5)
    elif label_text:
        ax.set_xlabel(label_text, fontsize=preset.label_pt, color=INK_DARK, labelpad=3.0)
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
    lo_raw = vmin - 0.08 * span
    hi_raw = vmax + 0.10 * span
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
) -> None:
    is_journal = preset.key in ("journal_90mm", "journal_120mm")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_linewidth(preset.spine_lw)
    ax.spines["bottom"].set_linewidth(preset.spine_lw)
    ax.spines["left"].set_color(INK_DARK)
    ax.spines["bottom"].set_color(INK_DARK)
    ax.tick_params(
        axis="both",
        which="major",
        direction="out" if is_journal else "out",
        width=preset.tick_lw,
        length=2.5 if is_journal else (3.2 if preset.key == "compact_85mm" else 4.0),
        labelsize=preset.tick_pt,
        colors=INK_DARK,
        pad=2.0 if is_journal else 2.5,
    )
    ax.tick_params(
        axis="both",
        which="minor",
        direction="out",
        width=0.5 if is_journal else max(0.75, preset.tick_lw * 0.9),
        length=1.5 if is_journal else 2.0,
    )

    if is_numeric_x:
        if log_x:
            ax.xaxis.set_major_locator(LogLocator(base=10.0, numticks=preset.max_ticks))
        else:
            ax.xaxis.set_major_locator(MaxNLocator(nbins=preset.max_ticks, min_n_ticks=preset.min_ticks))
    if not keep_custom_yticks:
        if log_y:
            ax.yaxis.set_major_locator(LogLocator(base=10.0, numticks=preset.max_ticks))
        elif is_journal:
            ax.yaxis.set_major_locator(MaxNLocator(nbins=preset.max_ticks, steps=[1, 2, 5, 10], min_n_ticks=preset.min_ticks))
        else:
            ax.yaxis.set_major_locator(MaxNLocator(nbins=preset.max_ticks, min_n_ticks=preset.min_ticks))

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
    step_h = (0.145 if preset.key in ("compact_85mm", "journal_90mm") else 0.125) * spacing
    tick_h = span * (0.028 if preset.key in ("compact_85mm", "journal_90mm") else 0.024)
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
        ax.text(
            (x1 + x2) / 2.0,
            lbl_y,
            it["label"],
            ha="center",
            va="bottom",
            fontsize=preset.annot_pt,
            color=ink_dark,
            zorder=7,
        )
        max_top = max(max_top, lbl_y + span * 0.085)

    ax.set_ylim(y_lo, max(max_top, y_hi + span * (0.12 + step_h)))
    report.metadata["n_brackets_drawn"] = len(placed)
    report.metadata["n_verified_brackets"] = sum(1 for it in placed if it["source"] == "verified")
    report.metadata["n_manual_brackets"] = sum(1 for it in placed if it["source"] != "verified")
    report.metadata["bracket_tiers"] = {f"{it['g1']} vs {it['g2']}": it["_tier"] for it in placed}
    return True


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
    preset = _resolve_preset(st)
    report = PlotReport(metadata={"plot_type": ptype, "preset": preset.key})

    proof_mode = str(st.get("proofing", "none") or "none").strip().lower()
    raw_palette = list(st.get("palette") or DEFAULT_PALETTE)
    palette = [apply_proofing_color(c, proof_mode) for c in raw_palette]
    ink_dark = apply_proofing_color(INK_DARK, proof_mode)

    error_mode = str(st.get("error_bars", "sd") or "sd")
    user_marker = str(st.get("marker", "o") or "o")
    base_pt_size = float(st.get("point_size", preset.marker_size))
    # In compact/journal mode cap oversized user defaults while allowing smaller adjustments
    is_journal = preset.key in ("journal_90mm", "journal_120mm")
    is_compact = preset.key in ("compact_85mm", "journal_90mm", "journal_120mm")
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
    ymin_ov = st.get("ymin")
    ymax_ov = st.get("ymax")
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

    err_short = {"sd": "SD", "sem": "SEM", "ci95": "95% CI", "none": "mean"}.get(error_mode, error_mode)

    def calc_err(arr: np.ndarray) -> float:
        if len(arr) < 2 or error_mode == "none":
            return 0.0
        sd = float(np.std(arr, ddof=1))
        if error_mode == "sd":
            return sd
        sem = sd / math.sqrt(len(arr))
        if error_mode == "sem":
            return float(sem)
        t_crit = float(stats.t.ppf(0.975, df=len(arr) - 1))
        return float(t_crit * sem)

    footnotes: list[str] = []
    is_numeric_x = ptype in ("xy", "xy_line")
    legend_kwargs: dict[str, Any] = {
        "frameon": False,
        "fontsize": preset.legend_pt,
        "handletextpad": 0.4,
        "columnspacing": 0.8,
        "borderaxespad": 0.3,
    }
    custom_legend_handles: list[Line2D] | None = None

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
                        ax.text(
                            ex + x_span * 0.025,
                            ey,
                            sname,
                            fontsize=preset.legend_pt,
                            color=col_c,
                            fontweight="semibold",
                            va="center",
                            ha="left",
                            clip_on=False,
                        )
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
                    s=point_size,
                    alpha=alpha,
                    edgecolor="#ffffff",
                    linewidth=0.55,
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

        xlab = _format_axis_label(xcol, xlabel_ov, x_unit, ptype=ptype)
        ylab = _format_axis_label(ycol, ylabel_ov, y_unit, ptype=ptype)
        _set_axis_label_with_note(ax, xlab, footnotes, preset)
        ax.set_ylabel(ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=3.0)
        ax.set_title(title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=(16 if (show_legend and legend_kwargs.get("loc") == "lower center") else 5) if show_title else 4)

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

            if is_journal:
                sum_offset = 0.32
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
                        if len(usub) == 2:
                            jx = gi + np.array([-0.11, 0.11])
                        elif len(usub) == 1:
                            jx = np.array([gi - 0.08])
                        else:
                            jx = gi + rng_g.uniform(-0.11, 0.11, size=len(usub))
                        ax.scatter(
                            jx,
                            usub,
                            s=max(11.0, point_size * 0.30),
                            marker="s",
                            facecolor=to_rgba(u_colors[u], 0.55),
                            edgecolor=u_colors[u],
                            linewidths=0.35,
                            zorder=3,
                        )
                        ax.scatter(
                            [gi],
                            [u_mean],
                            color=u_colors[u],
                            s=point_size,
                            marker="D",
                            edgecolor=ink_dark,
                            linewidths=0.45,
                            zorder=4,
                        )
                    umeans = sub.groupby(unit_col)["_y"].mean().to_numpy(dtype=float)
                    if len(umeans) > 0:
                        m_val = float(np.mean(umeans))
                        err = calc_err(umeans)
                        sx = gi + sum_offset
                        if err > 0:
                            ax.errorbar(
                                [sx],
                                [m_val],
                                yerr=[err],
                                color=ink_dark,
                                elinewidth=preset.err_lw,
                                capsize=preset.capsize,
                                capthick=preset.err_lw,
                                fmt="none",
                                zorder=3,
                            )
                        ax.hlines(m_val, sx - 0.10, sx + 0.10, color=ink_dark, lw=preset.mean_lw, zorder=3)
                    xtick_labels.append(g if not show_title else f"{g}\n(N={len(grp_units)}, {len(sub)} obs)")

                if connect_units and len(groups) >= 2:
                    for u in units:
                        gmap = unit_means_by_group[u]
                        for gi in range(len(groups) - 1):
                            if gi in gmap and (gi + 1) in gmap:
                                ax.plot(
                                    [gi, gi + 1],
                                    [gmap[gi], gmap[gi + 1]],
                                    color=u_colors[u],
                                    lw=preset.pair_lw,
                                    alpha=0.70,
                                    zorder=2,
                                )

                max_u_show = 6
                custom_legend_handles = [
                    Line2D(
                        [], [], ls="none", marker="D", markersize=4.2,
                        markerfacecolor=u_colors[u], markeredgecolor=ink_dark,
                        markeredgewidth=0.4, label=_expand_unit_legend_label(u, unit_col),
                    )
                    for u in units[:max_u_show]
                ]
                if len(units) > max_u_show:
                    custom_legend_handles.append(
                        Line2D([], [], ls="none", marker="none", label=f"+{len(units) - max_u_show} more")
                    )
                custom_legend_handles += [
                    Line2D(
                        [], [], ls="none", marker="s", markersize=3.0,
                        markerfacecolor="#808080", markeredgecolor="#666666",
                        markeredgewidth=0.35, alpha=0.8, label="Single observation",
                    ),
                    Line2D(
                        [], [], color=ink_dark, lw=preset.mean_lw, marker="|",
                        markersize=7.0, markeredgewidth=preset.err_lw, label=f"Mean ± {err_short}",
                    ),
                ]
                show_legend = True
                legend_kwargs = {
                    "frameon": False,
                    "fontsize": preset.legend_pt,
                    "loc": "best",
                    "borderaxespad": 0.2,
                    "handletextpad": 0.5,
                    "labelspacing": 0.35,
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
                ax.set_title(title, fontsize=preset.title_pt, color=ink_dark, pad=title_pad)
            else:
                unit_pl = _pluralize_unit(unit_col, n_units_total)
                ax.set_title(
                    f"{title}  (SuperPlot: N={n_units_total} {unit_pl}, {n_cells_total} obs, {err_short})",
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
                    ax.plot(
                        [gi - preset.mean_half_width, gi + preset.mean_half_width],
                        [m_val, m_val],
                        color=ink_dark,
                        lw=preset.mean_lw,
                        zorder=4,
                    )
                xtick_labels.append(f"{g}\n(N={len(fin)})")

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
            ax.set_title("" if not show_title else (title if is_compact else f"{title}  (Paired by {pair_col})"), fontsize=preset.title_pt, color=ink_dark, pad=title_pad if show_title else 4)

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
                rng_g = np.random.default_rng(200 + gi)
                jx = gi + rng_g.uniform(-0.12, 0.12, size=len(ys))
                ax.scatter(
                    jx,
                    ys,
                    color=col_c,
                    marker=mk,
                    s=point_size * 0.85,
                    alpha=alpha,
                    edgecolor="#ffffff",
                    linewidth=0.55,
                    zorder=3,
                )
                if pseudo_rep.is_detected and scol and scol in work.columns:
                    ug = int(work[grp_series == g][scol].dropna().nunique())
                    xtick_labels.append(f"{g}\n(N={ug}, {len(ys)} obs)")
                else:
                    xtick_labels.append(f"{g}\n(n={len(ys)})")

            if small_n_groups:
                footnotes.append("Median line; n<5 shown as points only")
            else:
                footnotes.append("Box: IQR, line: median, whiskers: 1.5×IQR")
            if pseudo_rep.is_detected and scol:
                report.warn(f"Nested data detected ({pseudo_rep.n_observations} obs in {pseudo_rep.n_units} {scol}s) — do not treat observations as independent animals; consider SuperPlot.")
                footnotes.append(f"obs-level; {pseudo_rep.n_units} {scol}s")
            ax.set_title(title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=title_pad if show_title else 4)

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
                rng_g = np.random.default_rng(150 + gi)
                jx = gi + rng_g.uniform(-0.12, 0.12, size=len(ys))
                ax.scatter(
                    jx,
                    ys,
                    color=col_c,
                    marker=mk,
                    s=point_size * 0.85,
                    alpha=alpha,
                    edgecolor="#ffffff",
                    linewidth=0.55,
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
                    xtick_labels.append(f"{g}\n(n={len(ys)})")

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
            ax.set_title(title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=title_pad if show_title else 4)

        else:  # grouped_scatter
            xtick_labels = []
            for gi, g in enumerate(groups):
                ys = work[grp_series == g]["_y"].to_numpy(dtype=float)
                if len(ys) == 0:
                    xtick_labels.append(f"{g}\n(n=0)")
                    continue
                col_c = palette[gi % len(palette)]
                mk = MARKER_CYCLE[gi % len(MARKER_CYCLE)]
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
                    xtick_labels.append(f"{g}\n(n={len(ys)})")

            if pseudo_rep.is_detected and scol:
                report.warn(f"Nested data detected ({pseudo_rep.n_observations} obs in {pseudo_rep.n_units} {scol}s) — do not treat observations as independent animals; consider SuperPlot.")
                footnotes.append(f"Mean ± {err_short} (obs-level; {pseudo_rep.n_units} {scol}s, not independent)")
            else:
                footnotes.append(f"Mean ± {err_short}")
            ax.set_title(title if show_title else "", fontsize=preset.title_pt, color=ink_dark, pad=title_pad if show_title else 4)

        ax.set_xticks(x_pos)
        ax.set_xticklabels(xtick_labels, fontsize=preset.tick_pt, color=ink_dark)
        if ptype == "superplot" and is_journal:
            ax.set_xlim(-0.5, len(groups) - 1 + 0.60)
        else:
            ax.set_xlim(-0.55, len(groups) - 0.45)
        ylab = _format_axis_label(ycol, ylabel_ov, y_unit, ptype=ptype)
        ax.set_ylabel(ylab, fontsize=preset.label_pt, color=ink_dark, labelpad=3.0)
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
    if ymin_ov is not None or ymax_ov is not None:
        cur_lo, cur_hi = ax.get_ylim()
        ax.set_ylim(ymin_ov if ymin_ov is not None else cur_lo, ymax_ov if ymax_ov is not None else cur_hi)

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
        parts.append(
            f"SuperPlot showing individual observations (n = {n_obs}) nested within N = {n_units} {unit_name}s; "
            f"diamonds = unit means, squares = single observations, offset bars = Mean ± {err_lbl}."
        )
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
) -> PlotReport:
    """Render onto a fresh publication-sized Figure and export SVG / PDF / TIFF (300 dpi) / PNG (600 dpi).

    Never exports grayscale/CVD proofing overlays and refuses to write files when
    `PlotReport.is_exportable` is False.
    """
    from matplotlib.figure import Figure

    export_style = dict(style or {})
    export_style.pop("proofing", None)
    preset = _resolve_preset(export_style)
    fmt_l = fmt.strip().lower()
    if fmt_l == "png":
        dpi = 600
    elif fmt_l == "tiff":
        dpi = 300
    else:
        dpi = 300

    # Ensure TrueType PDF font embedding globally as well as inside context
    mpl.rcParams["pdf.fonttype"] = 42
    mpl.rcParams["ps.fonttype"] = 42
    mpl.rcParams["svg.fonttype"] = "none"

    with mpl.rc_context(JOURNAL_RC):
        fig = Figure(
            figsize=(preset.width_mm * MM, preset.height_mm * MM),
            dpi=dpi,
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
        fig.savefig(
            out,
            format=fmt_l,
            dpi=dpi if fmt_l in ("tiff", "png") else None,
            facecolor="#ffffff",
        )
    return report
