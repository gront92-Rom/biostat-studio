"""Multi-panel publication Figure Layout composer (A, B, C, D).

Delegates all rendering and publication export to headless `plot_engine.py`
and supports persisting/reloading `LayoutSpec` objects shared with AI agents.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("QtAgg")
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import QByteArray, QMimeData, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from biostat_studio.core.models import ExportBlockedError, LayoutSpec
from biostat_studio.ui.physical_canvas import FixedPhysicalSizeCanvas, PhysicalPageStage
from biostat_studio.ui.plot_engine import (
    LAYOUT_TEMPLATES,
    PRESET_ITEMS,
    PlotReport,
    audit_layout_quality,
    build_layout_caption,
    export_layout_figure,
    layout_dimensions_mm,
    render_layout_figure,
    render_layout_preview_png,
    resolve_layout_template,
)


class LayoutView(QWidget):
    layoutSaveRequested = Signal(str, object, list)  # layout_id, (nrows, ncols), panel_ids

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._sources: list[dict[str, Any]] = []
        self._combos: list[QComboBox] = []
        self._panel_lbls: list[QLabel] = []
        self._panel_reports: list[tuple[str, PlotReport]] = []
        self._last_blocking: list[str] = []
        self._active_layout_id: str = ""
        self._suppress_emit = False

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)

        # Compact 2-row toolbar (fits standard 1280/1366 monitors without clipping)
        top1 = QHBoxLayout()
        top1.setSpacing(6)
        top1.addWidget(QLabel("Saved:"))
        self.layout_combo = QComboBox()
        self.layout_combo.setMinimumContentsLength(5)
        self.layout_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.layout_combo.setMinimumWidth(90)
        self.layout_combo.setMaximumWidth(185)
        self.layout_combo.addItem("(unsaved)", "")
        self.layout_combo.currentIndexChanged.connect(self._on_saved_layout_selected)
        top1.addWidget(self.layout_combo)

        self.btn_save_layout = QPushButton("Save")
        self.btn_save_layout.setStyleSheet("padding: 4px 8px;")
        self.btn_save_layout.setToolTip("Save current multi-panel layout to SQLite (shared with CLI/MCP agents)")
        self.btn_save_layout.clicked.connect(self._emit_save_layout)
        top1.addWidget(self.btn_save_layout)

        top1.addWidget(QLabel("Template:"))
        self.grid_combo = QComboBox()
        self.grid_combo.setMinimumContentsLength(5)
        self.grid_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.grid_combo.setMinimumWidth(95)
        self.grid_combo.setMaximumWidth(195)
        for t_key, t_meta in LAYOUT_TEMPLATES.items():
            self.grid_combo.addItem(t_meta["label"], t_meta["grid"])
            self.grid_combo.setItemData(self.grid_combo.count() - 1, t_key, role=0x0101)
        self.grid_combo.currentIndexChanged.connect(self._on_template_changed)
        top1.addWidget(self.grid_combo)

        self.style_preset_combo = QComboBox()
        self.style_preset_combo.setMinimumContentsLength(5)
        self.style_preset_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.style_preset_combo.setMinimumWidth(100)
        self.style_preset_combo.setMaximumWidth(205)
        self.style_preset_combo.setToolTip("Apply uniform journal/presentation preset across all panels")
        self.style_preset_combo.addItem("Compact 85 mm (default)", "")
        self.style_preset_combo.addItem("Keep each panel's preset", "keep_panel")
        for lbl, key in PRESET_ITEMS:
            if key != "compact_85mm":
                self.style_preset_combo.addItem(lbl, key)
        self.style_preset_combo.currentIndexChanged.connect(self.render)
        top1.addWidget(self.style_preset_combo)

        self.case_combo = QComboBox()
        self.case_combo.setMinimumContentsLength(4)
        self.case_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.case_combo.setMinimumWidth(68)
        self.case_combo.setMaximumWidth(125)
        self.case_combo.setToolTip("Panel label style: A–F (AHA/JCB/Cell) or a–f (Nature/NCB)")
        self.case_combo.addItem("Auto", "auto")
        self.case_combo.addItem("A, B, C", "upper")
        self.case_combo.addItem("a, b, c (Nature)", "lower")
        self.case_combo.currentIndexChanged.connect(self.render)
        top1.addWidget(self.case_combo)

        self.hide_titles_chk = QCheckBox("No titles")
        self.hide_titles_chk.setToolTip("Hide redundant inner subplot titles for clean journal figures")
        self.hide_titles_chk.stateChanged.connect(self.render)
        top1.addWidget(self.hide_titles_chk)
        top1.addStretch(1)
        root.addLayout(top1)

        top2 = QHBoxLayout()
        top2.setSpacing(4)
        self.status_lbl = QLabel("Assign panels A–F from project tables/graphs")
        self.status_lbl.setStyleSheet("color: #4b5d70; font-size: 12px;")
        self.status_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status_lbl.setMinimumWidth(60)
        top2.addWidget(self.status_lbl, 1)

        self.btn_audit = QPushButton("QC Audit")
        self.btn_audit.setStyleSheet("padding: 4px 7px;")
        self.btn_audit.clicked.connect(self.open_qc_audit_dialog)
        self.btn_copy_ppt = QPushButton("Copy for PowerPoint")
        self.btn_copy_ppt.setObjectName("primaryAction")
        self.btn_copy_ppt.setStyleSheet("padding: 4px 8px;")
        self.btn_copy_ppt.setToolTip("Copy crisp high-DPI PNG + bitmap to clipboard for PowerPoint/Word (Ctrl+Shift+C)")
        self.btn_copy_ppt.clicked.connect(lambda: self.copy_to_clipboard(silent=False))
        self.dpi_combo = QComboBox()
        self.dpi_combo.setMinimumContentsLength(4)
        self.dpi_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.dpi_combo.setMinimumWidth(72)
        self.dpi_combo.addItem("Auto DPI", None)
        self.dpi_combo.addItem("300 dpi", 300)
        self.dpi_combo.addItem("450 dpi", 450)
        self.dpi_combo.addItem("600 dpi", 600)
        self.btn_svg = QPushButton("SVG")
        self.btn_svg.setToolTip("Export Layout as SVG vector")
        self.btn_pdf = QPushButton("PDF")
        self.btn_pdf.setToolTip("Export Layout as PDF (TrueType fonts)")
        self.btn_eps = QPushButton("EPS")
        self.btn_eps.setToolTip("Export Layout as EPS vector")
        self.btn_png = QPushButton("PNG")
        self.btn_png.setToolTip("Export Layout as PNG (default 600 dpi)")
        self.btn_tiff = QPushButton("TIFF")
        self.btn_tiff.setToolTip("Export Layout as TIFF LZW (default 300 dpi)")
        for b in (self.btn_svg, self.btn_pdf, self.btn_eps, self.btn_png, self.btn_tiff):
            b.setStyleSheet("padding: 4px 7px;")
        self.btn_svg.clicked.connect(lambda: self.export_layout("svg"))
        self.btn_pdf.clicked.connect(lambda: self.export_layout("pdf"))
        self.btn_eps.clicked.connect(lambda: self.export_layout("eps"))
        self.btn_png.clicked.connect(lambda: self.export_layout("png"))
        self.btn_tiff.clicked.connect(lambda: self.export_layout("tiff"))
        for b in (self.btn_audit, self.btn_copy_ppt, self.dpi_combo, self.btn_svg, self.btn_pdf, self.btn_eps, self.btn_png, self.btn_tiff):
            top2.addWidget(b)
        root.addLayout(top2)

        self._copy_shortcut = QShortcut(QKeySequence("Ctrl+Shift+C"), self)
        self._copy_shortcut.activated.connect(lambda: self.copy_to_clipboard(silent=False))

        pick_grid = QGridLayout()
        pick_grid.setHorizontalSpacing(8)
        pick_grid.setVerticalSpacing(4)
        for i, letter in enumerate(("A", "B", "C", "D", "E", "F")):
            cell = QHBoxLayout()
            cell.setSpacing(4)
            lbl = QLabel(f"<b>{letter}:</b>")
            cb = QComboBox()
            cb.setMinimumContentsLength(6)
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumWidth(80)
            cb.currentIndexChanged.connect(self.render)
            cell.addWidget(lbl)
            cell.addWidget(cb, 1)
            pick_grid.addLayout(cell, i // 3, i % 3)
            self._panel_lbls.append(lbl)
            self._combos.append(cb)
        for col_i in range(3):
            pick_grid.setColumnStretch(col_i, 1)
        root.addLayout(pick_grid)
        self._sync_panel_picker_visibility()

        self.fig = Figure(figsize=(175.0 / 25.4, 132.0 / 25.4), dpi=105, facecolor="#ffffff", layout="constrained")
        self.canvas = FixedPhysicalSizeCanvas(self.fig, 175.0, 132.0)
        self.page_stage = PhysicalPageStage(self.canvas)
        root.addWidget(self.page_stage, 1)

        cap_row = QHBoxLayout()
        self.caption_box = QPlainTextEdit()
        self.caption_box.setReadOnly(True)
        self.caption_box.setMaximumHeight(58)
        self.caption_box.setPlaceholderText("Auto-generated composite multi-panel figure caption")
        self.btn_copy_caption = QPushButton("Copy caption")
        self.btn_copy_caption.setFixedHeight(28)
        self.btn_copy_caption.clicked.connect(lambda: QApplication.clipboard().setText(self.caption_box.toPlainText()))
        cap_row.addWidget(self.caption_box, 1)
        cap_row.addWidget(self.btn_copy_caption, 0, Qt.AlignTop)
        root.addLayout(cap_row)

        self._saved_layouts: dict[str, LayoutSpec] = {}

    def current_template_key(self) -> str:
        t_key = str(self.grid_combo.itemData(self.grid_combo.currentIndex(), role=0x0101) or "")
        return t_key or "grid_2x2"

    def current_layout_options(self) -> dict[str, Any]:
        return {
            "template": self.current_template_key(),
            "style_preset": str(self.style_preset_combo.currentData() or ""),
            "panel_case": self.current_panel_case(),
            "hide_panel_titles": self.hide_titles_chk.isChecked(),
        }

    def _sync_panel_picker_visibility(self) -> None:
        _tk, meta = resolve_layout_template(self.grid_combo.currentData() or (2, 2), {"template": self.current_template_key()})
        n_p = int(meta["n_panels"])
        for i, (lbl, cb) in enumerate(zip(self._panel_lbls, self._combos)):
            vis = i < n_p
            lbl.setVisible(vis)
            cb.setVisible(vis)

    def _on_template_changed(self, *_args: Any) -> None:
        self._sync_panel_picker_visibility()
        self.render()

    def _layout_size_mm(self) -> tuple[float, float]:
        return layout_dimensions_mm(self.grid_combo.currentData(), layout_options=self.current_layout_options())

    def set_saved_layouts(self, layouts: list[LayoutSpec], *, select_id: str = "") -> None:
        self._saved_layouts = {lay.layout_id: lay for lay in layouts}
        prev = select_id or self._active_layout_id or str(self.layout_combo.currentData() or "")
        self.layout_combo.blockSignals(True)
        self.layout_combo.clear()
        self.layout_combo.addItem("(unsaved)", "")
        for lay in layouts:
            flag = " [STALE]" if lay.is_stale else ""
            self.layout_combo.addItem(f"{lay.name} (r{lay.revision}){flag}", lay.layout_id)
        idx = self.layout_combo.findData(prev)
        self.layout_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.layout_combo.blockSignals(False)

    def load_layout_spec(self, spec: LayoutSpec) -> None:
        self._active_layout_id = spec.layout_id
        self._suppress_emit = True
        try:
            idx_l = self.layout_combo.findData(spec.layout_id)
            if idx_l >= 0:
                self.layout_combo.blockSignals(True)
                self.layout_combo.setCurrentIndex(idx_l)
                self.layout_combo.blockSignals(False)
            opts = dict(spec.options or {})
            t_req = str(opts.get("template", "") or "")
            idx_g = -1
            if t_req:
                for i in range(self.grid_combo.count()):
                    if self.grid_combo.itemData(i, role=0x0101) == t_req:
                        idx_g = i
                        break
            if idx_g < 0:
                idx_g = self.grid_combo.findData(tuple(spec.grid))
            if idx_g >= 0:
                self.grid_combo.blockSignals(True)
                self.grid_combo.setCurrentIndex(idx_g)
                self.grid_combo.blockSignals(False)
            self._sync_panel_picker_visibility()
            idx_sp = self.style_preset_combo.findData(str(opts.get("style_preset", "") or ""))
            self.style_preset_combo.blockSignals(True)
            self.style_preset_combo.setCurrentIndex(idx_sp if idx_sp >= 0 else 0)
            self.style_preset_combo.blockSignals(False)
            idx_cs = self.case_combo.findData(str(opts.get("panel_case", "auto") or "auto"))
            self.case_combo.blockSignals(True)
            self.case_combo.setCurrentIndex(idx_cs if idx_cs >= 0 else 0)
            self.case_combo.blockSignals(False)
            self.hide_titles_chk.blockSignals(True)
            self.hide_titles_chk.setChecked(bool(opts.get("hide_panel_titles", False)))
            self.hide_titles_chk.blockSignals(False)
            for i, cb in enumerate(self._combos):
                pid = spec.panel_ids[i] if i < len(spec.panel_ids) else ""
                cb.blockSignals(True)
                pidx = cb.findData(pid)
                cb.setCurrentIndex(pidx if pidx >= 0 else 0)
                cb.blockSignals(False)
        finally:
            self._suppress_emit = False
        self.render()

    def _on_saved_layout_selected(self) -> None:
        lid = str(self.layout_combo.currentData() or "")
        self._active_layout_id = lid
        if lid and lid in self._saved_layouts:
            self.load_layout_spec(self._saved_layouts[lid])

    def _emit_save_layout(self) -> None:
        nrows, ncols = self.grid_combo.currentData()
        _tk, meta = resolve_layout_template((int(nrows), int(ncols)), self.current_layout_options())
        count = int(meta["n_panels"])
        panel_ids = [str(self._combos[i].currentData() or "") for i in range(min(count, len(self._combos)))]
        self.layoutSaveRequested.emit(self._active_layout_id, (int(nrows), int(ncols)), panel_ids)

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
        _tk, meta = resolve_layout_template((int(nrows), int(ncols)), self.current_layout_options())
        count = int(meta["n_panels"])
        by_id = {s["id"]: s for s in self._sources}
        out: list[dict[str, Any] | None] = []
        for i in range(min(count, len(self._combos))):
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

    def current_panel_case(self) -> str:
        return str(self.case_combo.currentData() or "auto")

    def run_qc_audit(self) -> dict[str, Any]:
        return audit_layout_quality(
            self.grid_combo.currentData(),
            self._active_panels(),
            panel_case=self.current_panel_case(),
            layout_options=self.current_layout_options(),
        )

    def open_qc_audit_dialog(self) -> None:
        audit = self.run_qc_audit()
        lines = [
            f"Overall: {audit['overall_status'].upper()}  ·  Layout ({audit['width_mm']:.0f} × {audit['height_mm']:.0f} mm)",
            "",
        ]
        icon_map = {"pass": "PASS", "warning": "WARN", "fail": "FAIL"}
        for chk in audit["checks"]:
            lines.append(f"[{icon_map.get(chk['status'], chk['status'])}] {chk['label']}: {chk['detail']}")
        QMessageBox.information(self, "Layout Figure Audit (S10.3)", "\n".join(lines))

    def render(self) -> None:
        w_mm, h_mm = self._layout_size_mm()
        self.canvas.set_physical_size_mm(w_mm, h_mm)
        self.page_stage.relayout_canvas()
        panels = self._active_panels()
        lopts = self.current_layout_options()
        reports, blocking, warnings = render_layout_figure(
            self.fig,
            self.grid_combo.currentData(),
            panels,
            panel_case=self.current_panel_case(),
            layout_options=lopts,
        )
        self._panel_reports = reports
        self._last_blocking = blocking
        self.caption_box.setPlainText(
            build_layout_caption(
                self.grid_combo.currentData(),
                panels,
                reports,
                panel_case=self.current_panel_case(),
                layout_options=lopts,
            )
        )

        has_any = any(p is not None for p in panels)
        for b in (self.btn_copy_ppt, self.btn_svg, self.btn_pdf, self.btn_eps, self.btn_png, self.btn_tiff):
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
            self.status_lbl.setText("Combined publication layout ready (SVG / PDF / PNG / TIFF)")
            self.status_lbl.setStyleSheet("color: #1f7a68; font-weight: 500; font-size: 12px;")
            self.status_lbl.setToolTip("No blocking issues or warnings.")
        self.canvas.draw_idle()

    def copy_to_clipboard(self, *, dpi: int | None = None, silent: bool = True) -> bool:
        """Render the layout as high-DPI PNG + bitmap onto the clipboard for PowerPoint/Word."""
        blocking = self._check_blocked()
        panels = self._active_panels()
        if not any(p is not None for p in panels):
            blocking.append("No panels assigned to layout.")
        if blocking:
            if not silent:
                QMessageBox.warning(self, "Copy blocked", "\n".join(blocking))
            return False
        eff_dpi = int(dpi or self.dpi_combo.currentData() or 300)
        png_bytes, _w, _h, b_issues, _warns = render_layout_preview_png(
            self.grid_combo.currentData(),
            panels,
            dpi=eff_dpi,
            proofing="none",
            panel_case=self.current_panel_case(),
            layout_options=self.current_layout_options(),
        )
        if b_issues:
            if not silent:
                QMessageBox.warning(self, "Copy blocked", "\n".join(b_issues))
            return False
        qimg = QImage.fromData(png_bytes, "PNG")
        if qimg.isNull():
            return False
        dpm = int(round(eff_dpi / 0.0254))
        qimg.setDotsPerMeterX(dpm)
        qimg.setDotsPerMeterY(dpm)
        mime = QMimeData()
        mime.setImageData(qimg)
        mime.setData("image/png", QByteArray(png_bytes))
        QApplication.clipboard().setMimeData(mime)
        self.btn_copy_ppt.setText(f"Copied ({eff_dpi} dpi) ✓")
        QTimer.singleShot(2200, lambda: self.btn_copy_ppt.setText("Copy for PowerPoint"))
        return True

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

        try:
            export_layout_figure(
                target,
                fmt,
                self.grid_combo.currentData(),
                self._active_panels(),
                dpi=self.dpi_combo.currentData(),
                panel_case=self.current_panel_case(),
                layout_options=self.current_layout_options(),
            )
        except ExportBlockedError as exc:
            if output_path is None:
                QMessageBox.warning(self, "Layout export blocked", str(exc))
            return False
        return True
