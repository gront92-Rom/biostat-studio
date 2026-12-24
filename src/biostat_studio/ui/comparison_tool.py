"""Interactive comparison statistics bracket dialogs for BioStat Studio.

Supports:
- Attaching verified pairwise comparisons from current Python/R analysis runs.
- Creating explicit manual / custom comparison annotations (clearly flagged as unlinked).
- Managing visibility, tier stacking, Y offset, label formatting, ns filtering, and line style.
"""

from __future__ import annotations

import uuid
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from biostat_studio.ui.plot_engine import (
    BRACKET_FORMAT_ITEMS,
    BRACKET_STYLE_ITEMS,
    format_stat_label,
)


def _uid_bracket() -> str:
    return f"brk_{uuid.uuid4().hex[:8]}"


def _pair_key(g1: str, g2: str) -> frozenset[str]:
    return frozenset((str(g1).strip(), str(g2).strip()))


def _parse_optional_p(text: str) -> float | None:
    s = str(text or "").strip().replace(",", ".")
    if not s:
        return None
    if s.startswith("<"):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if 0.0 <= v <= 1.0 else None


class AddComparisonDialog(QDialog):
    """Dialog to add or edit a single comparison bracket (verified or manual)."""

    def __init__(
        self,
        groups: list[str],
        verified_brackets: list[dict[str, Any]],
        *,
        initial_g1: str = "",
        initial_g2: str = "",
        existing: dict[str, Any] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit comparison bracket" if existing else "Add comparison bracket")
        self.setMinimumWidth(430)
        self._groups = list(groups)
        self._verified = list(verified_brackets)
        self._existing = dict(existing) if existing else None
        self.run_test_requested = False

        root = QVBoxLayout(self)

        # Pair selection
        pair_box = QGroupBox("Compared groups")
        pf = QFormLayout(pair_box)
        self.g1_combo = QComboBox()
        self.g2_combo = QComboBox()
        for g in self._groups:
            self.g1_combo.addItem(g, g)
            self.g2_combo.addItem(g, g)
        if existing:
            self._set_combo(self.g1_combo, str(existing.get("g1", "")))
            self._set_combo(self.g2_combo, str(existing.get("g2", "")))
        else:
            if initial_g1:
                self._set_combo(self.g1_combo, initial_g1)
            if initial_g2:
                self._set_combo(self.g2_combo, initial_g2)
            elif len(self._groups) >= 2 and self.g1_combo.currentIndex() == 0:
                self.g2_combo.setCurrentIndex(1)
        pf.addRow("Group 1:", self.g1_combo)
        pf.addRow("Group 2:", self.g2_combo)
        root.addWidget(pair_box)

        # Source selection: Verified vs Manual
        src_box = QGroupBox("Statistic source")
        slay = QVBoxLayout(src_box)
        self.rb_verified = QRadioButton("Verified BioStat analysis result")
        self.rb_manual = QRadioButton("Manual / custom annotation (unlinked — warning shown)")
        slay.addWidget(self.rb_verified)

        self.verified_combo = QComboBox()
        self._refresh_verified_combo()
        slay.addWidget(self.verified_combo)

        slay.addWidget(self.rb_manual)
        mf = QFormLayout()
        self.manual_p_edit = QLineEdit()
        self.manual_p_edit.setPlaceholderText("e.g. 0.012 (optional)")
        self.manual_label_edit = QLineEdit()
        self.manual_label_edit.setPlaceholderText("e.g. **, ns, p = 0.004 (optional override)")
        mf.addRow("p-value (0–1):", self.manual_p_edit)
        mf.addRow("Custom label:", self.manual_label_edit)
        slay.addLayout(mf)

        self.btn_run_test = QPushButton("Run verified statistical test…")
        self.btn_run_test.clicked.connect(self._on_run_test)
        slay.addWidget(self.btn_run_test, 0, Qt.AlignLeft)
        root.addWidget(src_box)

        # Placement controls
        pos_box = QGroupBox("Placement")
        posf = QFormLayout(pos_box)
        self.tier_combo = QComboBox()
        self.tier_combo.addItem("Auto (smart non-overlapping)", None)
        for t in range(9):
            self.tier_combo.addItem(f"Tier {t}", t)
        self.offset_spin = QDoubleSpinBox()
        self.offset_spin.setRange(-0.30, 0.60)
        self.offset_spin.setSingleStep(0.05)
        self.offset_spin.setDecimals(2)
        self.offset_spin.setValue(0.0)
        posf.addRow("Vertical tier:", self.tier_combo)
        posf.addRow("Fine Y offset:", self.offset_spin)
        root.addWidget(pos_box)

        # Initialize source mode
        if existing:
            is_ver = str(existing.get("source", "manual")).lower() == "verified" and bool(self._verified)
            self.rb_verified.setChecked(is_ver)
            self.rb_manual.setChecked(not is_ver)
            if existing.get("p") is not None:
                self.manual_p_edit.setText(f"{float(existing['p']):.6g}")
            self.manual_label_edit.setText(str(existing.get("label", "") or ""))
            if existing.get("tier") is not None:
                self._set_combo(self.tier_combo, int(existing["tier"]))
            self.offset_spin.setValue(float(existing.get("y_offset", 0.0) or 0.0))
        else:
            has_match = self._find_matching_verified_index() >= 0
            if self._verified and has_match:
                self.rb_verified.setChecked(True)
            elif self._verified and not initial_g1:
                self.rb_verified.setChecked(True)
            else:
                self.rb_manual.setChecked(True)

        self.g1_combo.currentIndexChanged.connect(self._on_pair_changed)
        self.g2_combo.currentIndexChanged.connect(self._on_pair_changed)
        self.rb_verified.toggled.connect(self._sync_enabled)
        self._sync_enabled()

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def _set_combo(self, cb: QComboBox, data: Any) -> None:
        idx = cb.findData(data)
        if idx >= 0:
            cb.setCurrentIndex(idx)

    def _find_matching_verified_index(self) -> int:
        pk = _pair_key(self.g1_combo.currentData() or "", self.g2_combo.currentData() or "")
        for i in range(self.verified_combo.count()):
            br = self.verified_combo.itemData(i)
            if isinstance(br, dict) and _pair_key(br.get("g1", ""), br.get("g2", "")) == pk:
                return i
        return -1

    def _refresh_verified_combo(self) -> None:
        self.verified_combo.clear()
        if not self._verified:
            self.verified_combo.addItem("(no current verified comparisons for this table)", None)
            self.rb_verified.setEnabled(False)
            return
        self.rb_verified.setEnabled(True)
        pk = _pair_key(self.g1_combo.currentData() or "", self.g2_combo.currentData() or "")
        ordered = sorted(
            self._verified,
            key=lambda b: (0 if _pair_key(b.get("g1", ""), b.get("g2", "")) == pk else 1, str(b.get("g1", "")), str(b.get("g2", ""))),
        )
        for br in ordered:
            p_txt = format_stat_label(p=br.get("p"), fmt="stars_p")
            m_txt = str(br.get("method_id", "") or "run")
            self.verified_combo.addItem(f"{br['g1']} vs {br['g2']} — {p_txt} [{m_txt}]", br)

    def _on_pair_changed(self) -> None:
        if self._verified:
            self._refresh_verified_combo()
            idx = self._find_matching_verified_index()
            if idx >= 0:
                self.verified_combo.setCurrentIndex(idx)

    def _sync_enabled(self) -> None:
        use_ver = self.rb_verified.isChecked() and bool(self._verified)
        self.verified_combo.setEnabled(use_ver)
        self.manual_p_edit.setEnabled(not use_ver)
        self.manual_label_edit.setEnabled(not use_ver)

    def _on_run_test(self) -> None:
        self.run_test_requested = True
        self.reject()

    def _on_accept(self) -> None:
        g1 = str(self.g1_combo.currentData() or "")
        g2 = str(self.g2_combo.currentData() or "")
        if not g1 or not g2 or g1 == g2:
            QMessageBox.warning(self, "Invalid pair", "Select two distinct groups to compare.")
            return
        if self.rb_verified.isChecked():
            if not isinstance(self.verified_combo.currentData(), dict):
                QMessageBox.warning(self, "No verified result", "Run a statistical test first or choose Manual annotation.")
                return
        else:
            p_txt = self.manual_p_edit.text().strip()
            lbl_txt = self.manual_label_edit.text().strip()
            p_val = _parse_optional_p(p_txt)
            if p_txt and p_val is None:
                QMessageBox.warning(self, "Invalid p-value", "Enter a numeric p-value between 0 and 1, or leave blank and provide a custom label.")
                return
            if p_val is None and not lbl_txt:
                QMessageBox.warning(self, "Missing annotation", "Provide a numeric p-value (0–1) or a custom label (e.g. '*', 'p < 0.01', 'ns').")
                return
        self.accept()

    def get_annotation(self) -> dict[str, Any]:
        ann_id = str(self._existing.get("id", "")) if self._existing else _uid_bracket()
        if not ann_id:
            ann_id = _uid_bracket()
        visible = bool(self._existing.get("visible", True)) if self._existing else True
        tier = self.tier_combo.currentData()
        y_off = float(self.offset_spin.value())

        if self.rb_verified.isChecked() and isinstance(self.verified_combo.currentData(), dict):
            br = self.verified_combo.currentData()
            return {
                "id": ann_id,
                "g1": str(br["g1"]),
                "g2": str(br["g2"]),
                "source": "verified",
                "p": float(br["p"]),
                "label": "",
                "run_id": str(br.get("run_id", "")),
                "analysis_id": str(br.get("analysis_id", "")),
                "method_id": str(br.get("method_id", "")),
                "tier": tier,
                "y_offset": y_off,
                "visible": visible,
            }
        p_val = _parse_optional_p(self.manual_p_edit.text())
        return {
            "id": ann_id,
            "g1": str(self.g1_combo.currentData() or ""),
            "g2": str(self.g2_combo.currentData() or ""),
            "source": "manual",
            "p": p_val,
            "label": self.manual_label_edit.text().strip(),
            "run_id": "",
            "analysis_id": "",
            "method_id": "",
            "tier": tier,
            "y_offset": y_off,
            "visible": visible,
        }


class ComparisonBracketsDialog(QDialog):
    """Full manager for comparison brackets, formatting, ns filtering, and verified imports."""

    def __init__(
        self,
        groups: list[str],
        annotations: list[dict[str, Any]],
        verified_brackets: list[dict[str, Any]],
        options: dict[str, Any] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Comparison statistics brackets")
        self.resize(700, 470)
        self._groups = list(groups)
        self._annotations: list[dict[str, Any]] = [dict(a) for a in annotations]
        self._verified = list(verified_brackets)
        self.run_test_requested = False
        opts = options or {}

        root = QVBoxLayout(self)

        # Quick import toolbar
        top = QHBoxLayout()
        n_ver = len(self._verified)
        self.avail_lbl = QLabel(
            f"Verified comparisons available: <b>{n_ver}</b>"
            if n_ver
            else "No verified comparisons available — run a test or add manual annotation."
        )
        top.addWidget(self.avail_lbl, 1)
        self.btn_add_all = QPushButton("Add all verified")
        self.btn_add_sig = QPushButton("Add significant (p < 0.05)")
        self.btn_add_pair = QPushButton("Add pair…")
        self.btn_run_test = QPushButton("Run test…")
        self.btn_add_all.setEnabled(n_ver > 0)
        self.btn_add_sig.setEnabled(n_ver > 0)
        self.btn_add_all.clicked.connect(lambda: self._import_verified(significant_only=False))
        self.btn_add_sig.clicked.connect(lambda: self._import_verified(significant_only=True))
        self.btn_add_pair.clicked.connect(self._add_pair)
        self.btn_run_test.clicked.connect(self._on_run_test)
        for b in (self.btn_add_all, self.btn_add_sig, self.btn_add_pair, self.btn_run_test):
            top.addWidget(b)
        root.addLayout(top)

        # Annotations table
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Show", "Pair", "Source", "p / Label", "Tier", "Offset"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.itemChanged.connect(self._on_item_changed)
        root.addWidget(self.table, 1)

        # Row actions
        row_btns = QHBoxLayout()
        self.btn_up = QPushButton("Move up (tier +1)")
        self.btn_down = QPushButton("Move down (tier -1)")
        self.btn_edit = QPushButton("Edit…")
        self.btn_remove = QPushButton("Remove")
        self.btn_clear = QPushButton("Clear all")
        self.btn_up.clicked.connect(lambda: self._nudge_tier(1))
        self.btn_down.clicked.connect(lambda: self._nudge_tier(-1))
        self.btn_edit.clicked.connect(self._edit_selected)
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_clear.clicked.connect(self._clear_all)
        for b in (self.btn_up, self.btn_down, self.btn_edit, self.btn_remove, self.btn_clear):
            row_btns.addWidget(b)
        row_btns.addStretch(1)
        root.addLayout(row_btns)

        # Display options
        opt_box = QGroupBox("Bracket appearance")
        olay = QHBoxLayout(opt_box)
        olay.addWidget(QLabel("Format:"))
        self.fmt_combo = QComboBox()
        for label, key in BRACKET_FORMAT_ITEMS:
            self.fmt_combo.addItem(label, key)
        idx_f = self.fmt_combo.findData(str(opts.get("bracket_format", "stars_p")))
        self.fmt_combo.setCurrentIndex(idx_f if idx_f >= 0 else 0)
        olay.addWidget(self.fmt_combo)

        self.hide_ns_chk = QCheckBox("Hide ns (p ≥ 0.05)")
        self.hide_ns_chk.setChecked(bool(opts.get("bracket_hide_ns", False)))
        olay.addWidget(self.hide_ns_chk)

        olay.addWidget(QLabel("Style:"))
        self.style_combo = QComboBox()
        for label, key in BRACKET_STYLE_ITEMS:
            self.style_combo.addItem(label, key)
        idx_s = self.style_combo.findData(str(opts.get("bracket_line_style", "bracket")))
        self.style_combo.setCurrentIndex(idx_s if idx_s >= 0 else 0)
        olay.addWidget(self.style_combo)

        olay.addWidget(QLabel("Spacing:"))
        self.spacing_spin = QDoubleSpinBox()
        self.spacing_spin.setRange(0.6, 2.0)
        self.spacing_spin.setSingleStep(0.1)
        self.spacing_spin.setValue(float(opts.get("bracket_spacing", 1.0) or 1.0))
        olay.addWidget(self.spacing_spin)
        root.addWidget(opt_box)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

        self.fmt_combo.currentIndexChanged.connect(self._reload_table)
        self._suppress_tbl = False
        self._reload_table()

    def _reload_table(self) -> None:
        self._suppress_tbl = True
        try:
            self.table.setRowCount(len(self._annotations))
            fmt = str(self.fmt_combo.currentData() or "stars_p")
            for i, ann in enumerate(self._annotations):
                chk = QTableWidgetItem()
                chk.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
                chk.setCheckState(Qt.Checked if ann.get("visible", True) else Qt.Unchecked)
                self.table.setItem(i, 0, chk)

                pair_it = QTableWidgetItem(f"{ann.get('g1', '')} vs {ann.get('g2', '')}")
                pair_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(i, 1, pair_it)

                src = str(ann.get("source", "manual")).lower()
                src_txt = f"Verified ({ann.get('method_id', '')})" if src == "verified" else "Manual (unlinked)"
                src_it = QTableWidgetItem(src_txt)
                src_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(i, 2, src_it)

                lbl_txt = format_stat_label(p=ann.get("p"), label=str(ann.get("label", "") or ""), fmt=fmt)
                lbl_it = QTableWidgetItem(lbl_txt)
                lbl_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(i, 3, lbl_it)

                t_val = ann.get("tier")
                t_it = QTableWidgetItem("Auto" if t_val is None else str(t_val))
                t_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(i, 4, t_it)

                o_it = QTableWidgetItem(f"{float(ann.get('y_offset', 0.0) or 0.0):+.2f}")
                o_it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(i, 5, o_it)
        finally:
            self._suppress_tbl = False

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._suppress_tbl or item.column() != 0:
            return
        r = item.row()
        if 0 <= r < len(self._annotations):
            self._annotations[r]["visible"] = item.checkState() == Qt.Checked

    def _import_verified(self, *, significant_only: bool) -> None:
        existing_keys = {
            (_pair_key(a.get("g1", ""), a.get("g2", "")), str(a.get("run_id", "")))
            for a in self._annotations
            if a.get("source") == "verified"
        }
        gset = set(self._groups)
        for br in self._verified:
            if gset and (br["g1"] not in gset or br["g2"] not in gset):
                continue
            if significant_only and float(br["p"]) >= 0.05:
                continue
            key = (_pair_key(br["g1"], br["g2"]), str(br.get("run_id", "")))
            if key in existing_keys:
                continue
            existing_keys.add(key)
            self._annotations.append({
                "id": _uid_bracket(),
                "g1": br["g1"],
                "g2": br["g2"],
                "source": "verified",
                "p": float(br["p"]),
                "label": "",
                "run_id": str(br.get("run_id", "")),
                "analysis_id": str(br.get("analysis_id", "")),
                "method_id": str(br.get("method_id", "")),
                "tier": None,
                "y_offset": 0.0,
                "visible": True,
            })
        self._reload_table()

    def _add_pair(self) -> None:
        if len(self._groups) < 2:
            QMessageBox.information(self, "Not enough groups", "At least 2 plotted groups are required to draw comparison brackets.")
            return
        dlg = AddComparisonDialog(self._groups, self._verified, parent=self)
        if dlg.exec():
            self._annotations.append(dlg.get_annotation())
            self._reload_table()
        elif dlg.run_test_requested:
            self._on_run_test()

    def _edit_selected(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._annotations)):
            return
        dlg = AddComparisonDialog(self._groups, self._verified, existing=self._annotations[row], parent=self)
        if dlg.exec():
            self._annotations[row] = dlg.get_annotation()
            self._reload_table()
        elif dlg.run_test_requested:
            self._on_run_test()

    def _nudge_tier(self, delta: int) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._annotations)):
            return
        cur = self._annotations[row].get("tier")
        nxt = max(0, (0 if cur is None else int(cur)) + delta)
        self._annotations[row]["tier"] = nxt
        self._reload_table()
        self.table.selectRow(row)

    def _remove_selected(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._annotations):
            del self._annotations[row]
            self._reload_table()

    def _clear_all(self) -> None:
        self._annotations.clear()
        self._reload_table()

    def _on_run_test(self) -> None:
        self.run_test_requested = True
        self.reject()

    def get_annotations(self) -> list[dict[str, Any]]:
        return [dict(a) for a in self._annotations]

    def get_options(self) -> dict[str, Any]:
        return {
            "bracket_format": str(self.fmt_combo.currentData() or "stars_p"),
            "bracket_hide_ns": self.hide_ns_chk.isChecked(),
            "bracket_line_style": str(self.style_combo.currentData() or "bracket"),
            "bracket_spacing": float(self.spacing_spin.value()),
        }
