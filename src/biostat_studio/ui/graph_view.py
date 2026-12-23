"""Publication GraphView with customizable axes, legend, colors, symbols, error bars, and curve fit overlay."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("QtAgg")
import numpy as np
import pandas as pd
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from scipy import stats

from biostat_studio.core.models import AnalysisResult, ColumnMeta, ColumnRole

DEFAULT_PALETTE = ["#2d6491", "#1f7a68", "#c28538", "#b44c3c", "#6f5b9e", "#3b8299"]


def extract_verified_fit(result: AnalysisResult | None) -> dict[str, Any] | None:
    """Extract fitted curve parameters ONLY from a current, non-stale, ok AnalysisResult."""
    if result is None or result.status != "ok" or result.is_stale:
        return None
    if result.method_id not in ("nonlinear_regression", "dose_response"):
        return None
    for tbl in result.summary_tables:
        t_low = str(tbl.get("title", "")).lower()
        if "parameter" in t_low or "drc" in t_low or "lm (linear)" in t_low or "nls (" in t_low:
            params: dict[str, float] = {}
            for r in tbl.get("rows", []):
                raw_val = r.get("estimate") if r.get("estimate") is not None else r.get("Estimate")
                if raw_val is None:
                    continue
                try:
                    params[str(r.get("param", ""))] = float(raw_val)
                except (TypeError, ValueError):
                    continue
            if params:
                # Normalize R drc (b/c/d/e:(Intercept)) and nls lowercase keys
                norm: dict[str, float] = dict(params)
                if "y0" in norm and "Y0" not in norm:
                    norm["Y0"] = norm["y0"]
                if "plateau" in norm and "Plateau" not in norm:
                    norm["Plateau"] = norm["plateau"]
                if "k" in norm and "K" not in norm:
                    norm["K"] = norm["k"]
                if all(k in norm for k in ("b:(Intercept)", "c:(Intercept)", "d:(Intercept)", "e:(Intercept)")):
                    norm["hill_slope"] = -norm["b:(Intercept)"]
                    norm["bottom"] = norm["c:(Intercept)"]
                    norm["top"] = norm["d:(Intercept)"]
                    e_val = norm["e:(Intercept)"]
                    if e_val > 0:
                        norm["log10_EC50"] = float(np.log10(e_val))
                return {
                    "run_id": result.run_id,
                    "method_id": result.method_id,
                    "model": str(result.metrics.get("model", "")),
                    "params": norm,
                    "r_squared": result.metrics.get("r_squared"),
                }
    return None


def extract_stat_brackets(result: AnalysisResult | None) -> list[dict[str, Any]]:
    """Extract pairwise p-values strictly from a current, non-stale, ok AnalysisResult.

    GraphView NEVER computes p-values on its own.
    """
    if result is None or result.status != "ok" or result.is_stale:
        return []
    brackets: list[dict[str, Any]] = []
    if result.method_id in ("ttest_independent", "ttest_paired", "mann_whitney", "wilcoxon_signed_rank"):
        comp = str(result.metrics.get("comparison", ""))
        pval = result.metrics.get("p_value")
        sep = " - " if " - " in comp else (" vs " if " vs " in comp else None)
        if sep and pval is not None:
            g1, g2 = [s.strip() for s in comp.split(sep, 1)]
            brackets.append({"g1": g1, "g2": g2, "p": float(pval), "run_id": result.run_id})
    elif result.method_id == "one_way_anova":
        for tbl in result.summary_tables:
            if "post-hoc" in str(tbl.get("title", "")).lower():
                for r in tbl.get("rows", []):
                    if "group1" in r and "group2" in r and "p-adj" in r:
                        brackets.append({"g1": str(r["group1"]), "g2": str(r["group2"]), "p": float(r["p-adj"]), "run_id": result.run_id})
                    elif "comparison" in r and "p_adj" in r and " vs " in str(r["comparison"]):
                        g1, g2 = [s.strip() for s in str(r["comparison"]).split(" vs ", 1)]
                        brackets.append({"g1": g1, "g2": g2, "p": float(r["p_adj"]), "run_id": result.run_id})
    return brackets


def _p_label(p: float) -> str:
    if p < 0.0001:
        return "**** (p<0.0001)"
    if p < 0.001:
        return f"*** (p={p:.1e})"
    if p < 0.01:
        return f"** (p={p:.3f})"
    if p < 0.05:
        return f"* (p={p:.3f})"
    return f"ns (p={p:.3f})"


def render_plot_to_axes(
    ax: Any,
    title: str,
    cols: list[ColumnMeta],
    rows: list[list[Any]],
    ptype: str = "grouped_scatter",
    style: dict[str, Any] | None = None,
    verified_fit: dict[str, Any] | None = None,
    stat_brackets: list[dict[str, Any]] | None = None,
) -> None:
    """Reusable renderer used by both GraphView and A–D Figure Layout.

    Architectural rule:
    - Never performs silent curve fitting (uses `verified_fit` only).
    - Never computes p-values (uses `stat_brackets` only).
    """
    st = style or {}
    palette = list(st.get("palette") or DEFAULT_PALETTE)
    error_mode = str(st.get("error_bars", "sd"))
    marker = str(st.get("marker", "o"))
    point_size = float(st.get("point_size", 42))
    alpha = float(st.get("alpha", 0.78))
    show_legend = bool(st.get("show_legend", False))
    log_x = bool(st.get("log_x", False))
    log_y = bool(st.get("log_y", False))
    fit_mode = str(st.get("fit_mode", "none"))
    xlabel_ov = str(st.get("xlabel", "")).strip()
    ylabel_ov = str(st.get("ylabel", "")).strip()
    ymin_ov = st.get("ymin")
    ymax_ov = st.get("ymax")

    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    if not cols or not rows:
        ax.text(0.5, 0.5, "No data to plot", ha="center", va="center", color="#64748b")
        return

    df = pd.DataFrame(rows, columns=[c.name for c in cols])
    val_cols = [c.name for c in cols if c.role == ColumnRole.VALUE]
    grp_cols = [c.name for c in cols if c.role in (ColumnRole.GROUP, ColumnRole.FACTOR)]
    subj_cols = [c.name for c in cols if c.role == ColumnRole.SUBJECT]
    x_cols = [c.name for c in cols if c.role == ColumnRole.TIME_OR_DOSE]

    ycol = val_cols[0] if val_cols else cols[-1].name
    gcol = grp_cols[0] if grp_cols else None
    scol = subj_cols[0] if subj_cols else None
    rng = np.random.default_rng(42)

    def calc_err(arr: np.ndarray) -> float:
        if len(arr) < 2 or error_mode == "none":
            return 0.0
        sd = float(np.std(arr, ddof=1))
        if error_mode == "sd":
            return sd
        sem = sd / np.sqrt(len(arr))
        if error_mode == "sem":
            return float(sem)
        # 95% CI
        t_crit = float(stats.t.ppf(0.975, df=len(arr) - 1))
        return float(t_crit * sem)

    if ptype == "xy" and x_cols:
        xcol = x_cols[0]
        x = pd.to_numeric(df[xcol], errors="coerce")
        y = pd.to_numeric(df[ycol], errors="coerce")
        mask = x.notna() & y.notna()
        xv = x[mask].to_numpy(dtype=float)
        yv = y[mask].to_numpy(dtype=float)
        ax.scatter(xv, yv, color=palette[0], marker=marker, s=point_size, alpha=alpha,
                   edgecolor="white", linewidth=0.6, label="Data")
        if log_x and len(xv) and (xv > 0).all():
            ax.set_xscale("log")
        if fit_mode != "none":
            if verified_fit is not None:
                p = verified_fit["params"]
                xg = np.linspace(xv.min(), xv.max(), 200)
                if "slope" in p and "intercept" in p:
                    ax.plot(xg, p["intercept"] + p["slope"] * xg, color=palette[1], lw=2.0,
                            label=f"Verified linear ({verified_fit['run_id']})")
                elif "Y0" in p and "Plateau" in p and "K" in p:
                    ax.plot(xg, p["Plateau"] + (p["Y0"] - p["Plateau"]) * np.exp(-p["K"] * xg), color=palette[1], lw=2.0,
                            label=f"Verified exp ({verified_fit['run_id']})")
                elif "bottom" in p and "top" in p and "log10_EC50" in p and "hill_slope" in p and (xv > 0).all():
                    lx_g = np.linspace(np.log10(xv.min()), np.log10(xv.max()), 200)
                    ax.plot(np.power(10.0, lx_g), p["bottom"] + (p["top"] - p["bottom"]) / (1.0 + 10.0 ** ((p["log10_EC50"] - lx_g) * p["hill_slope"])),
                            color=palette[1], lw=2.0, label=f"Verified 4PL ({verified_fit['run_id']})")
                else:
                    ax.text(0.02, 0.96, f"Verified fit ({verified_fit['run_id']}) has unsupported curve shape",
                            transform=ax.transAxes, fontsize=7.8, color="#8f2f21", va="top")
            else:
                ax.text(0.02, 0.96, "No verified fit run — run Dose–response / Nonlinear regression first",
                        transform=ax.transAxes, fontsize=7.8, color="#8f2f21", va="top")
        ax.set_xlabel(xlabel_ov or xcol)
        ax.set_ylabel(ylabel_ov or ycol)
        ax.set_title(title, fontsize=11)
    elif gcol is not None:
        df["_y"] = pd.to_numeric(df[ycol], errors="coerce")
        work = df.dropna(subset=["_y", gcol]).copy()
        groups = list(dict.fromkeys(work[gcol].astype(str).tolist()))
        x_pos = np.arange(len(groups))

        if ptype == "superplot" and scol:
            units = list(dict.fromkeys(work[scol].astype(str).tolist()))
            u_colors = {u: palette[i % len(palette)] for i, u in enumerate(units)}
            for gi, g in enumerate(groups):
                sub = work[work[gcol].astype(str) == g]
                for u in units:
                    usub = sub[sub[scol].astype(str) == u]["_y"].to_numpy(dtype=float)
                    if len(usub) == 0:
                        continue
                    jx = gi + rng.uniform(-0.18, 0.18, size=len(usub))
                    ax.scatter(jx, usub, color=u_colors[u], marker=marker, alpha=min(alpha, 0.45), s=point_size * 0.72, edgecolor="none")
                    ax.scatter([gi], [np.mean(usub)], color=u_colors[u], s=point_size * 2.2,
                               marker="D", edgecolor="#16202a", linewidth=0.8, zorder=4,
                               label=u if gi == 0 else None)
                umeans = sub.groupby(scol)["_y"].mean().to_numpy(dtype=float)
                if len(umeans) > 0:
                    m = float(np.mean(umeans))
                    err = calc_err(umeans)
                    ax.plot([gi - 0.22, gi + 0.22], [m, m], color="#16202a", lw=2.2, zorder=5)
                    if err > 0:
                        ax.errorbar([gi], [m], yerr=[err], color="#16202a", capsize=5, lw=1.4, zorder=5)
            err_lbl = {"sd": "SD", "sem": "SEM", "ci95": "95% CI", "none": "mean"}[error_mode]
            n_units_total = int(work[scol].nunique())
            n_cells_total = len(work)
            if st.get("compact"):
                ax.set_title(title, fontsize=9.5, pad=6)
            else:
                ax.set_title(f"{title}  (SuperPlot: N={n_units_total} {scol}s, {n_cells_total} obs, {err_lbl})", fontsize=10.2)
        elif ptype == "paired" and scol and len(groups) == 2:
            piv = work.pivot_table(index=scol, columns=gcol, values="_y", aggfunc="first")
            if len(piv.columns) == 2:
                for _, row in piv.iterrows():
                    vals = row.to_numpy(dtype=float)
                    if not np.any(np.isnan(vals)):
                        ax.plot([0, 1], vals, color="#94a3b8", lw=1.2, alpha=0.8, zorder=1)
            for gi, g in enumerate(groups):
                ys = work[work[gcol].astype(str) == g]["_y"].to_numpy(dtype=float)
                ax.scatter(np.full_like(ys, gi, dtype=float), ys, color=palette[gi % len(palette)],
                           marker=marker, s=point_size * 1.15, alpha=alpha, zorder=3, edgecolor="white", lw=0.7, label=g)
            ax.set_title(title, fontsize=11)
        elif ptype == "distribution":
            data_list = [work[work[gcol].astype(str) == g]["_y"].to_numpy(dtype=float) for g in groups]
            bp = ax.boxplot(data_list, positions=x_pos, widths=0.5, patch_artist=True, showfliers=False)
            for gi, patch in enumerate(bp["boxes"]):
                patch.set_facecolor(palette[gi % len(palette)])
                patch.set_alpha(0.28)
                patch.set_edgecolor(palette[gi % len(palette)])
            for gi, ys in enumerate(data_list):
                jx = gi + rng.uniform(-0.14, 0.14, size=len(ys))
                ax.scatter(jx, ys, color=palette[gi % len(palette)], marker=marker, s=point_size * 0.8,
                           alpha=alpha, edgecolor="white", lw=0.5, label=groups[gi])
            ax.set_title(title, fontsize=11)
        else:
            for gi, g in enumerate(groups):
                ys = work[work[gcol].astype(str) == g]["_y"].to_numpy(dtype=float)
                if len(ys) == 0:
                    continue
                jx = gi + rng.uniform(-0.14, 0.14, size=len(ys))
                ax.scatter(jx, ys, color=palette[gi % len(palette)], marker=marker, s=point_size, alpha=alpha,
                           edgecolor="white", lw=0.6, label=g)
                m = float(np.mean(ys))
                err = calc_err(ys)
                ax.plot([gi - 0.24, gi + 0.24], [m, m], color="#16202a", lw=2.2)
                if err > 0:
                    ax.errorbar([gi], [m], yerr=[err], color="#16202a", capsize=5, lw=1.4)
            ax.set_title(title, fontsize=11)

        ax.set_xticks(x_pos)
        ax.set_xticklabels(groups)
        ax.set_xlabel(xlabel_ov)
        ax.set_ylabel(ylabel_ov or ycol)
        # Draw statistical significance brackets strictly from verified AnalysisResult
        if st.get("show_brackets") and stat_brackets:
            g_to_x = {g: i for i, g in enumerate(groups)}
            y_lo, y_hi = ax.get_ylim()
            span = max(y_hi - y_lo, 1e-6)
            level = 0
            for br in stat_brackets:
                if br["g1"] in g_to_x and br["g2"] in g_to_x:
                    x1, x2 = g_to_x[br["g1"]], g_to_x[br["g2"]]
                    if x1 > x2:
                        x1, x2 = x2, x1
                    by = y_hi + span * (0.06 + level * 0.14)
                    bh = span * 0.03
                    ax.plot([x1, x1, x2, x2], [by, by + bh, by + bh, by], color="#16202a", lw=1.1)
                    ax.text((x1 + x2) / 2.0, by + bh * 1.15, _p_label(br["p"]),
                            ha="center", va="bottom", fontsize=7.8, color="#16202a")
                    level += 1
            if level > 0:
                ax.set_ylim(y_lo, y_hi + span * (0.14 + level * 0.14))
    else:
        ys = pd.to_numeric(df[ycol], errors="coerce").dropna().to_numpy(dtype=float)
        ax.hist(ys, bins=min(20, max(5, len(ys) // 2)), color=palette[0], alpha=alpha, edgecolor="white")
        ax.set_xlabel(xlabel_ov or ycol)
        ax.set_ylabel(ylabel_ov or "Count")
        ax.set_title(title, fontsize=11)

    if log_y:
        ax.set_yscale("log")
    if ymin_ov is not None or ymax_ov is not None:
        cur_lo, cur_hi = ax.get_ylim()
        ax.set_ylim(ymin_ov if ymin_ov is not None else cur_lo, ymax_ov if ymax_ov is not None else cur_hi)
    if show_legend:
        handles, labels = ax.get_legend_handles_labels()
        if handles:
            ax.legend(frameon=False, fontsize=8.5)
    ax.grid(axis="y", color="#e5e9ef", linestyle="--", linewidth=0.7)
    ax.set_axisbelow(True)


class GraphView(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._cols: list[ColumnMeta] = []
        self._rows: list[list[Any]] = []
        self._title = "Figure"
        self._is_stale = False
        self._has_error = False
        self._palette = list(DEFAULT_PALETTE)
        self._verified_fit: dict[str, Any] | None = None
        self._stat_brackets: list[dict[str, Any]] = []

        root = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Plot:"))
        self.plot_type = QComboBox()
        self.plot_type.addItem("Grouped scatter", "grouped_scatter")
        self.plot_type.addItem("SuperPlot (Animal/Donor nested)", "superplot")
        self.plot_type.addItem("Paired plot (connecting lines)", "paired")
        self.plot_type.addItem("Distribution (Box + points)", "distribution")
        self.plot_type.addItem("XY / Dose–response", "xy")
        self.plot_type.currentIndexChanged.connect(self.render)
        bar.addWidget(self.plot_type)

        self.stale_lbl = QLabel("")
        bar.addWidget(self.stale_lbl, 1)

        self.btn_svg = QPushButton("Export SVG")
        self.btn_pdf = QPushButton("Export PDF")
        self.btn_tiff = QPushButton("Export TIFF (300 dpi)")
        self.btn_svg.clicked.connect(lambda: self.export_figure("svg"))
        self.btn_pdf.clicked.connect(lambda: self.export_figure("pdf"))
        self.btn_tiff.clicked.connect(lambda: self.export_figure("tiff"))
        bar.addWidget(self.btn_svg)
        bar.addWidget(self.btn_pdf)
        bar.addWidget(self.btn_tiff)
        root.addLayout(bar)

        split = QSplitter(Qt.Horizontal)
        self.fig = Figure(figsize=(6.8, 4.4), dpi=110, facecolor="#ffffff")
        self.canvas = FigureCanvasQTAgg(self.fig)
        split.addWidget(self.canvas)

        # Clean publication customization sidebar
        ctrl_box = QGroupBox("Customize graph")
        ctrl_box.setMinimumWidth(240)
        ctrl_box.setMaximumWidth(285)
        cf = QFormLayout(ctrl_box)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Auto from table")
        self.xlabel_edit = QLineEdit()
        self.ylabel_edit = QLineEdit()
        self.ymin_edit = QLineEdit()
        self.ymin_edit.setPlaceholderText("auto")
        self.ymax_edit = QLineEdit()
        self.ymax_edit.setPlaceholderText("auto")
        self.err_combo = QComboBox()
        self.err_combo.addItem("SD", "sd")
        self.err_combo.addItem("SEM", "sem")
        self.err_combo.addItem("95% CI", "ci95")
        self.err_combo.addItem("None", "none")
        self.marker_combo = QComboBox()
        self.marker_combo.addItem("Circle (o)", "o")
        self.marker_combo.addItem("Square (s)", "s")
        self.marker_combo.addItem("Triangle (^)", "^")
        self.size_spin = QDoubleSpinBox()
        self.size_spin.setRange(12, 160)
        self.size_spin.setValue(42)
        self.fit_combo = QComboBox()
        self.fit_combo.addItem("No curve fit", "none")
        self.fit_combo.addItem("Linear OLS", "linear")
        self.fit_combo.addItem("Exp decay", "exp_decay")
        self.fit_combo.addItem("4PL / logEC50", "ll4")
        self.logx_chk = QCheckBox("Log X axis")
        self.logy_chk = QCheckBox("Log Y axis")
        self.legend_chk = QCheckBox("Show legend")
        self.brackets_chk = QCheckBox("Sig. brackets (verified run)")
        btn_color = QPushButton("Pick primary color…")
        btn_color.clicked.connect(self._pick_color)

        for w in (self.title_edit, self.xlabel_edit, self.ylabel_edit, self.ymin_edit, self.ymax_edit):
            w.editingFinished.connect(self.render)
        for c in (self.err_combo, self.marker_combo, self.fit_combo):
            c.currentIndexChanged.connect(self.render)
        self.size_spin.valueChanged.connect(self.render)
        for ck in (self.logx_chk, self.logy_chk, self.legend_chk, self.brackets_chk):
            ck.stateChanged.connect(self.render)

        cf.addRow("Title:", self.title_edit)
        cf.addRow("X label:", self.xlabel_edit)
        cf.addRow("Y label:", self.ylabel_edit)
        cf.addRow("Y min:", self.ymin_edit)
        cf.addRow("Y max:", self.ymax_edit)
        cf.addRow("Error bars:", self.err_combo)
        cf.addRow("Symbol:", self.marker_combo)
        cf.addRow("Point size:", self.size_spin)
        cf.addRow("XY fit:", self.fit_combo)
        cf.addRow("", self.logx_chk)
        cf.addRow("", self.logy_chk)
        cf.addRow("", self.legend_chk)
        cf.addRow("", self.brackets_chk)
        cf.addRow("", btn_color)

        split.addWidget(ctrl_box)
        split.setSizes([780, 250])
        root.addWidget(split, 1)

    def _pick_color(self) -> None:
        c = QColorDialog.getColor(QColor(self._palette[0]), self, "Primary group color")
        if c.isValid():
            self._palette[0] = c.name()
            self.render()

    def get_style(self) -> dict[str, Any]:
        def parse_lim(s: str) -> float | None:
            s = s.strip()
            if not s:
                return None
            try:
                return float(s)
            except ValueError:
                return None
        return {
            "palette": list(self._palette),
            "error_bars": self.err_combo.currentData(),
            "marker": self.marker_combo.currentData(),
            "point_size": float(self.size_spin.value()),
            "alpha": 0.78,
            "show_legend": self.legend_chk.isChecked(),
            "show_brackets": self.brackets_chk.isChecked(),
            "log_x": self.logx_chk.isChecked(),
            "log_y": self.logy_chk.isChecked(),
            "fit_mode": self.fit_combo.currentData(),
            "xlabel": self.xlabel_edit.text(),
            "ylabel": self.ylabel_edit.text(),
            "ymin": parse_lim(self.ymin_edit.text()),
            "ymax": parse_lim(self.ymax_edit.text()),
        }

    def set_data(
        self,
        title: str,
        structured_cols: list[ColumnMeta],
        structured_rows: list[list[Any]],
        is_stale: bool = False,
        has_error: bool = False,
        preferred_type: str | None = None,
        linked_result: AnalysisResult | None = None,
    ) -> None:
        self._title = title
        self._cols = structured_cols
        self._rows = structured_rows
        self._is_stale = is_stale
        self._has_error = has_error
        self._verified_fit = extract_verified_fit(linked_result)
        self._stat_brackets = extract_stat_brackets(linked_result)

        blocked = is_stale or has_error
        for b in (self.btn_svg, self.btn_pdf, self.btn_tiff):
            b.setEnabled(not blocked)
        if has_error:
            self.stale_lbl.setText("ERROR state — export blocked")
            self.stale_lbl.setStyleSheet("color: #8f2f21; font-weight: 600;")
        elif is_stale:
            self.stale_lbl.setText("STALE — export blocked until re-run")
            self.stale_lbl.setStyleSheet("color: #7a4b0b; font-weight: 600;")
        else:
            self.stale_lbl.setText("Publication export ready")
            self.stale_lbl.setStyleSheet("color: #1f7a68; font-weight: 500;")

        if preferred_type:
            idx = self.plot_type.findData(preferred_type)
            if idx >= 0:
                self.plot_type.blockSignals(True)
                self.plot_type.setCurrentIndex(idx)
                self.plot_type.blockSignals(False)
        self.render()

    def render(self) -> None:
        self.fig.clear()
        ax = self.fig.add_subplot(111)
        display_title = self.title_edit.text().strip() or self._title
        render_plot_to_axes(
            ax,
            display_title,
            self._cols,
            self._rows,
            self.plot_type.currentData(),
            self.get_style(),
            verified_fit=self._verified_fit,
            stat_brackets=self._stat_brackets,
        )
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def export_figure(self, fmt: str) -> None:
        if self._is_stale or self._has_error:
            QMessageBox.warning(self, "Export blocked", "Re-run the stale or failed analysis before exporting.")
            return
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in self._title)
        path, _ = QFileDialog.getSaveFileName(self, f"Export {fmt.upper()}", f"{safe_name}.{fmt}", f"{fmt.upper()} (*.{fmt})")
        if not path:
            return
        dpi = 300 if fmt == "tiff" else None
        self.fig.savefig(Path(path), format=fmt, dpi=dpi, bbox_inches="tight", facecolor="#ffffff")
