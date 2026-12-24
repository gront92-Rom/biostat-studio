"""Results view with stale banner, warnings, metrics, Methods draft, and reproducible script."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from biostat_studio.core.models import AnalysisResult
from biostat_studio.core.provenance import format_result_passport


def _fmt(val: Any) -> str:
    if val is None:
        return "—"
    if isinstance(val, float):
        if abs(val) < 1e-4 and val != 0.0:
            return f"{val:.3e}"
        return f"{val:.5g}"
    return str(val)


class ResultsView(QWidget):
    rerunRequested = Signal(str)  # analysis_id
    exportBundleRequested = Signal(str)  # analysis_id
    plotRequested = Signal(str)  # analysis_id

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._current: AnalysisResult | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        # Status banner
        self.banner = QFrame()
        blay = QHBoxLayout(self.banner)
        blay.setContentsMargins(12, 8, 12, 8)
        self.banner_lbl = QLabel("Select an analysis to view verified results.")
        self.banner_lbl.setWordWrap(True)
        self.banner_lbl.setStyleSheet("font-weight: 600;")
        self.btn_plot = QPushButton("Plot in Graph →")
        self.btn_plot.clicked.connect(self._on_plot)
        self.btn_rerun = QPushButton("Re-run now")
        self.btn_rerun.clicked.connect(self._on_rerun)
        self.btn_export = QPushButton("Export bundle…")
        self.btn_export.clicked.connect(self._on_export)
        blay.addWidget(self.banner_lbl, 1)
        blay.addWidget(self.btn_plot)
        blay.addWidget(self.btn_rerun)
        blay.addWidget(self.btn_export)
        root.addWidget(self.banner)

        self.tabs = QTabWidget()

        # Tab 1: Summary & Tables
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        self.summary_host = QWidget()
        self.summary_lay = QVBoxLayout(self.summary_host)
        self.summary_lay.setAlignment(Qt.AlignTop)
        scroll.setWidget(self.summary_host)
        self.tabs.addTab(scroll, "Summary && Tables")

        # Tab 2: Provenance & Methods
        prov_w = QWidget()
        play = QVBoxLayout(prov_w)
        self.passport_lbl = QLabel("")
        self.passport_lbl.setWordWrap(True)
        self.passport_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.passport_lbl.setStyleSheet(
            "background: #f1f5f9; border: 1px solid #d8dee6; border-radius: 6px; padding: 8px; font-family: Consolas, monospace; font-size: 12px;"
        )
        play.addWidget(self.passport_lbl)
        play.addWidget(QLabel("Methods draft (English):"))
        self.methods_en = QPlainTextEdit()
        self.methods_en.setReadOnly(True)
        self.methods_en.setMaximumHeight(130)
        play.addWidget(self.methods_en)
        play.addWidget(QLabel("Методы (Русский):"))
        self.methods_ru = QPlainTextEdit()
        self.methods_ru.setReadOnly(True)
        self.methods_ru.setMaximumHeight(130)
        play.addWidget(self.methods_ru)
        copy_row = QHBoxLayout()
        b_en = QPushButton("Copy EN Methods")
        b_en.clicked.connect(lambda: QApplication.clipboard().setText(self.methods_en.toPlainText()))
        b_ru = QPushButton("Copy RU Methods")
        b_ru.clicked.connect(lambda: QApplication.clipboard().setText(self.methods_ru.toPlainText()))
        copy_row.addWidget(b_en)
        copy_row.addWidget(b_ru)
        copy_row.addStretch(1)
        play.addLayout(copy_row)
        play.addStretch(1)
        self.tabs.addTab(prov_w, "Provenance && Methods")

        # Tab 3: Reproducible Script
        scr_w = QWidget()
        slay = QVBoxLayout(scr_w)
        self.script_view = QPlainTextEdit()
        self.script_view.setReadOnly(True)
        self.script_view.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        slay.addWidget(self.script_view, 1)
        srow = QHBoxLayout()
        b_cp = QPushButton("Copy script")
        b_cp.clicked.connect(lambda: QApplication.clipboard().setText(self.script_view.toPlainText()))
        b_sv = QPushButton("Save script…")
        b_sv.clicked.connect(self._save_script)
        srow.addWidget(b_cp)
        srow.addWidget(b_sv)
        srow.addStretch(1)
        slay.addLayout(srow)
        self.tabs.addTab(scr_w, "Reproducible Script")

        root.addWidget(self.tabs, 1)
        self._set_idle()

    def _set_idle(self) -> None:
        self.banner.setStyleSheet("background: #eef2f6; border: 1px solid #d8dee6; border-radius: 6px;")
        self.banner_lbl.setText("No analysis selected.")
        self.btn_plot.setEnabled(False)
        self.btn_rerun.setEnabled(False)
        self.btn_export.setEnabled(False)

    def clear_summary(self) -> None:
        while self.summary_lay.count():
            item = self.summary_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def show_result(self, result: AnalysisResult | None) -> None:
        self._current = result
        self.clear_summary()
        if result is None:
            self._set_idle()
            return

        self.btn_plot.setEnabled(True)
        self.btn_rerun.setEnabled(True)

        if result.status != "ok":
            self.banner.setStyleSheet("background: #fdf2f0; border: 1px solid #d9a098; border-radius: 6px;")
            self.banner_lbl.setStyleSheet("color: #8f2f21; font-weight: 600;")
            self.banner_lbl.setText(f"ERROR [{result.error_code}]: {result.error_message}")
            self.btn_export.setEnabled(False)
        elif result.is_stale:
            self.banner.setStyleSheet("background: #fff7e6; border: 1px solid #e0be78; border-radius: 6px;")
            self.banner_lbl.setStyleSheet("color: #7a4b0b; font-weight: 600;")
            self.banner_lbl.setText(
                "STALE — Source table changed after last run. Publication export is blocked until re-run."
            )
            self.btn_export.setEnabled(False)
        else:
            self.banner.setStyleSheet("background: #e9f5f2; border: 1px solid #9fd0c4; border-radius: 6px;")
            self.banner_lbl.setStyleSheet("color: #145447; font-weight: 600;")
            self.banner_lbl.setText(
                f"CURRENT · {result.engine_id} ({result.engine_version}) · rev {result.table_revision} · {result.duration_ms:.1f} ms"
            )
            self.btn_export.setEnabled(True)

        # Warnings
        for w in result.warnings:
            sev = w.get("severity", "warning")
            bg = "#fff7e6" if sev == "warning" else "#f1f5f9"
            bd = "#e0be78" if sev == "warning" else "#cbd5e1"
            fg = "#7a4b0b" if sev == "warning" else "#334155"
            wl = QLabel(f"[{w.get('code', 'NOTE')}] {w.get('message', '')}")
            wl.setWordWrap(True)
            wl.setStyleSheet(f"background: {bg}; border: 1px solid {bd}; color: {fg}; border-radius: 6px; padding: 6px 10px; font-size: 12px;")
            self.summary_lay.addWidget(wl)

        # Summary tables
        for tbl_spec in result.summary_tables:
            t_title = QLabel(str(tbl_spec.get("title", "Results")))
            t_title.setStyleSheet("font-size: 13px; font-weight: 600; color: #2d6491; margin-top: 8px;")
            self.summary_lay.addWidget(t_title)
            rows = tbl_spec.get("rows", [])
            if not rows:
                continue
            cols = list(rows[0].keys())
            tw = QTableWidget(len(rows), len(cols))
            tw.setHorizontalHeaderLabels(cols)
            tw.setEditTriggers(QTableWidget.NoEditTriggers)
            tw.setAlternatingRowColors(True)
            tw.verticalHeader().setVisible(False)
            row_h = 28
            tw.verticalHeader().setDefaultSectionSize(row_h)
            use_scroll = len(rows) > 12
            tw.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if use_scroll else Qt.ScrollBarAlwaysOff)
            tw.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            tw.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            tw.horizontalHeader().setStretchLastSection(False)
            fg_brush = QBrush(QColor("#16202a"))
            for r_i, rec in enumerate(rows):
                for c_i, ck in enumerate(cols):
                    raw_v = rec.get(ck)
                    it = QTableWidgetItem(_fmt(raw_v))
                    it.setForeground(fg_brush)
                    if isinstance(raw_v, (int, float)):
                        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    tw.setItem(r_i, c_i, it)
            tw.resizeColumnsToContents()
            hdr_h = max(32, tw.horizontalHeader().sizeHint().height())
            height = min(380, hdr_h + len(rows) * row_h + 8) if use_scroll else (hdr_h + len(rows) * row_h + 8)
            tw.setFixedHeight(height)
            self.summary_lay.addWidget(tw)

        # Advisory assumptions
        if result.assumptions:
            a_title = QLabel("Assumption checks (advisory only — never auto-switches test)")
            a_title.setStyleSheet("font-size: 13px; font-weight: 600; color: #526071; margin-top: 8px;")
            self.summary_lay.addWidget(a_title)
            cols = ["test", "statistic", "p_value", "note"]
            tw = QTableWidget(len(result.assumptions), len(cols))
            tw.setHorizontalHeaderLabels(cols)
            tw.setEditTriggers(QTableWidget.NoEditTriggers)
            tw.setAlternatingRowColors(True)
            tw.verticalHeader().setVisible(False)
            row_h = 28
            tw.verticalHeader().setDefaultSectionSize(row_h)
            use_scroll = len(result.assumptions) > 12
            tw.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if use_scroll else Qt.ScrollBarAlwaysOff)
            tw.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            tw.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            tw.horizontalHeader().setStretchLastSection(False)
            fg_brush = QBrush(QColor("#16202a"))
            for r_i, rec in enumerate(result.assumptions):
                for c_i, ck in enumerate(cols):
                    raw_v = rec.get(ck)
                    it = QTableWidgetItem(_fmt(raw_v))
                    it.setForeground(fg_brush)
                    if isinstance(raw_v, (int, float)):
                        it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    tw.setItem(r_i, c_i, it)
            tw.resizeColumnsToContents()
            hdr_h = max(32, tw.horizontalHeader().sizeHint().height())
            tw.setFixedHeight(min(380, hdr_h + len(result.assumptions) * row_h + 8) if use_scroll else (hdr_h + len(result.assumptions) * row_h + 8))
            self.summary_lay.addWidget(tw)

        self.summary_lay.addStretch(1)
        self.passport_lbl.setText(format_result_passport(result))
        self.methods_en.setPlainText(result.methods_text_en)
        self.methods_ru.setPlainText(result.methods_text_ru)
        self.script_view.setPlainText(result.generated_script)

    def _on_rerun(self) -> None:
        if self._current:
            self.rerunRequested.emit(self._current.analysis_id)

    def _on_plot(self) -> None:
        if self._current:
            self.plotRequested.emit(self._current.analysis_id)

    def _on_export(self) -> None:
        if self._current:
            self.exportBundleRequested.emit(self._current.analysis_id)

    def _save_script(self) -> None:
        if not self._current or not self._current.generated_script:
            return
        ext = "R" if self._current.generated_script_lang == "r" else "py"
        path, _ = QFileDialog.getSaveFileName(self, "Save reproducible script", f"analysis.{ext}", f"Script (*.{ext})")
        if path:
            Path(path).write_text(self._current.generated_script, encoding="utf-8")
