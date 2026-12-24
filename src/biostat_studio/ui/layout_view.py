"""Multi-panel publication Figure Layout composer (A, B, C, D).

Uses the dedicated `compact_85mm` typographic preset per panel and refuses
publication export if any active panel is stale, errored, or structurally blocked.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("QtAgg")
import matplotlib as mpl
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from biostat_studio.ui.plot_engine import JOURNAL_RC, PlotReport, render_plot_to_axes


class LayoutView(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._sources: list[dict[str, Any]] = []
        self._combos: list[QComboBox] = []
        self._panel_reports: list[tuple[str, PlotReport]] = []

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Grid:"))
        self.grid_combo = QComboBox()
        self.grid_combo.addItem("2 × 2 (Panels A–D, 175 mm)", (2, 2))
        self.grid_combo.addItem("1 × 2 (Panels A–B, 175 mm)", (1, 2))
        self.grid_combo.addItem("2 × 1 (Panels A–B, 85 mm)", (2, 1))
        self.grid_combo.currentIndexChanged.connect(self.render)
        top.addWidget(self.grid_combo)

        self.status_lbl = QLabel("Assign panels A–D from project tables/graphs")
        self.status_lbl.setStyleSheet("color: #4b5d70; font-size: 12px;")
        top.addWidget(self.status_lbl, 1)

        self.btn_svg = QPushButton("Export Layout SVG")
        self.btn_pdf = QPushButton("Export Layout PDF")
        self.btn_png = QPushButton("Export Layout PNG (600 dpi)")
        self.btn_tiff = QPushButton("Export Layout TIFF (300 dpi)")
        self.btn_svg.clicked.connect(lambda: self.export_layout("svg"))
        self.btn_pdf.clicked.connect(lambda: self.export_layout("pdf"))
        self.btn_png.clicked.connect(lambda: self.export_layout("png"))
        self.btn_tiff.clicked.connect(lambda: self.export_layout("tiff"))
        top.addWidget(self.btn_svg)
        top.addWidget(self.btn_pdf)
        top.addWidget(self.btn_png)
        top.addWidget(self.btn_tiff)
        root.addLayout(top)

        pick_row = QHBoxLayout()
        for letter in ("A", "B", "C", "D"):
            pick_row.addWidget(QLabel(f"<b>{letter}:</b>"))
            cb = QComboBox()
            cb.setMinimumWidth(140)
            cb.currentIndexChanged.connect(self.render)
            pick_row.addWidget(cb, 1)
            self._combos.append(cb)
        root.addLayout(pick_row)

        self.fig = Figure(figsize=(175.0 / 25.4, 130.0 / 25.4), dpi=105, facecolor="#ffffff", layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.fig)
        root.addWidget(self.canvas, 1)

    def _layout_size_mm(self) -> tuple[float, float]:
        nrows, ncols = self.grid_combo.currentData()
        width_mm = 175.0 if ncols == 2 else 85.0
        height_mm = 132.0 if nrows == 2 else 68.0
        return width_mm, height_mm

    def set_sources(self, sources: list[dict[str, Any]]) -> None:
        self._sources = sources
        for i, cb in enumerate(self._combos):
            prev_id = cb.currentData()
            cb.blockSignals(True)
            cb.clear()
            cb.addItem("(empty)", "")
            for s in sources:
                flag = " [STALE]" if s.get("is_stale") else (" [ERR]" if s.get("has_error") else "")
                cb.addItem(f"{s['title']}{flag}", s["id"])
            if prev_id:
                idx = cb.findData(prev_id)
                if idx >= 0:
                    cb.setCurrentIndex(idx)
            elif i < len(sources):
                cb.setCurrentIndex(i + 1)
            cb.blockSignals(False)
        self.render()

    def _active_panels(self) -> list[dict[str, Any] | None]:
        nrows, ncols = self.grid_combo.currentData()
        count = nrows * ncols
        by_id = {s["id"]: s for s in self._sources}
        out: list[dict[str, Any] | None] = []
        for i in range(count):
            sid = self._combos[i].currentData()
            out.append(by_id.get(sid) if sid else None)
        return out

    def _check_blocked(self) -> list[str]:
        issues: list[str] = []
        for p in self._active_panels():
            if not p:
                continue
            if p.get("has_error"):
                issues.append(f"Panel '{p['title']}' has an errored analysis.")
            if p.get("is_stale"):
                issues.append(f"Panel '{p['title']}' is STALE — re-run before exporting layout.")
        for label, rep in self._panel_reports:
            for bi in rep.blocking_issues:
                issues.append(f"Panel {label}: {bi}")
        return issues

    def _render_into_figure(self, fig: Figure) -> tuple[list[dict[str, Any] | None], list[tuple[str, PlotReport]]]:
        fig.clear()
        nrows, ncols = self.grid_combo.currentData()
        panels = self._active_panels()
        letters = ("A", "B", "C", "D")
        reports: list[tuple[str, PlotReport]] = []
        for i, src in enumerate(panels):
            ax = fig.add_subplot(nrows, ncols, i + 1)
            ax.text(
                -0.14,
                1.08,
                letters[i],
                transform=ax.transAxes,
                fontsize=8.0,
                fontweight="bold",
                color="#111827",
                va="bottom",
                ha="left",
            )
            if src is None:
                ax.axis("off")
                ax.text(0.5, 0.5, f"Panel {letters[i]} (empty)", ha="center", va="center", color="#94a3b8", fontsize=8.0)
            else:
                merged_style = dict(src.get("style") or {})
                merged_style["preset"] = "compact_85mm"
                merged_style["compact"] = True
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
                reports.append((letters[i], rep))
        return panels, reports

    def render(self) -> None:
        w_mm, h_mm = self._layout_size_mm()
        self.fig.set_size_inches(w_mm / 25.4, h_mm / 25.4, forward=False)
        panels, reports = self._render_into_figure(self.fig)
        self._panel_reports = reports

        blocking = self._check_blocked()
        warnings = [f"Panel {lbl}: {w}" for lbl, rep in reports for w in rep.warnings]
        has_any = any(p is not None for p in panels)
        for b in (self.btn_svg, self.btn_pdf, self.btn_png, self.btn_tiff):
            b.setEnabled(not blocking and has_any)
        if blocking:
            first = blocking[0]
            if len(first) > 74:
                first = first[:71] + "…"
            self.status_lbl.setText(f"EXPORT BLOCKED: {first}")
            self.status_lbl.setStyleSheet("color: #8f2f21; font-weight: 600; font-size: 12px;")
            self.status_lbl.setToolTip("\n".join(blocking))
        elif warnings:
            w0 = warnings[0]
            if len(w0) > 64:
                w0 = w0[:61] + "…"
            self.status_lbl.setText(f"Layout ready ({len(warnings)} warning{'s' if len(warnings) > 1 else ''}): {w0}")
            self.status_lbl.setStyleSheet("color: #7a4b0b; font-weight: 600; font-size: 12px;")
            self.status_lbl.setToolTip("\n".join(warnings))
        else:
            self.status_lbl.setText("Combined publication layout ready (SVG / PDF / TIFF 300 dpi)")
            self.status_lbl.setStyleSheet("color: #1f7a68; font-weight: 500; font-size: 12px;")
            self.status_lbl.setToolTip("No blocking issues or warnings.")
        self.canvas.draw_idle()

    def export_layout(self, fmt: str, output_path: str | Path | None = None) -> bool:
        blocking = self._check_blocked()
        if blocking:
            if output_path is None:
                QMessageBox.warning(self, "Layout export blocked", "\n".join(blocking))
            return False

        if output_path is None:
            path, _ = QFileDialog.getSaveFileName(self, f"Export Layout {fmt.upper()}", f"Figure_Layout.{fmt}", f"{fmt.upper()} (*.{fmt})")
            if not path:
                return False
            target = Path(path)
        else:
            target = Path(output_path)

        w_mm, h_mm = self._layout_size_mm()
        out_fig = Figure(figsize=(w_mm / 25.4, h_mm / 25.4), dpi=300, facecolor="#ffffff", layout="constrained")
        _panels, out_reports = self._render_into_figure(out_fig)
        out_blocking = [f"Panel {lbl}: {bi}" for lbl, rep in out_reports for bi in rep.blocking_issues]
        if out_blocking:
            if output_path is None:
                QMessageBox.warning(self, "Layout export blocked", "\n".join(out_blocking))
            return False

        fmt_l = fmt.strip().lower()
        target.parent.mkdir(parents=True, exist_ok=True)
        dpi = 600 if fmt_l == "png" else 300
        with mpl.rc_context(JOURNAL_RC):
            out_fig.savefig(
                target,
                format=fmt_l,
                dpi=dpi if fmt_l in ("tiff", "png") else None,
                facecolor="#ffffff",
            )
        return True
