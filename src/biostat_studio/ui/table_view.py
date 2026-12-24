"""Custom QTableView with Excel Ctrl+C/Ctrl+V auto-expand and grouped factor headers."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QTableView,
)

from biostat_studio.core.io_tabular import (
    detect_decimal_comma_tokens,
    looks_like_header_row,
    parse_clipboard_tsv,
    serialize_clipboard_tsv,
)
from biostat_studio.core.models import COLUMN_ROLE_LABELS, ColumnMeta, ColumnRole
from biostat_studio.ui.table_model import BioStatTableModel
from biostat_studio.ui.theme import ROLE_BADGE_COLORS


class ColumnMetaDialog(QDialog):
    """Dialog for editing column title, merged group header, subgroup, and role."""

    def __init__(self, meta: ColumnMeta, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Column properties — {meta.name}")
        self.setMinimumWidth(380)
        layout = QFormLayout(self)

        self.name_edit = QLineEdit(meta.name)
        self.group_edit = QLineEdit(meta.group_header)
        self.group_edit.setPlaceholderText("Optional merged header (e.g. WT, TAC, Vehicle)")
        self.sub_edit = QLineEdit(meta.subgroup_header)
        self.sub_edit.setPlaceholderText("Optional subgroup header (e.g. 2 Hz, 4 Hz)")
        self.unit_edit = QLineEdit(meta.unit_level)
        self.unit_edit.setPlaceholderText("e.g. animal, donor, cell, patient")
        self.role_combo = QComboBox()
        for role in ColumnRole:
            self.role_combo.addItem(COLUMN_ROLE_LABELS[role], role)
        idx = self.role_combo.findData(meta.role)
        if idx >= 0:
            self.role_combo.setCurrentIndex(idx)

        layout.addRow("Column name:", self.name_edit)
        layout.addRow("Role:", self.role_combo)
        layout.addRow("Merged group header:", self.group_edit)
        layout.addRow("Subgroup header:", self.sub_edit)
        layout.addRow("Unit level:", self.unit_edit)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        layout.addRow(btns)

    def get_meta(self) -> ColumnMeta:
        return ColumnMeta(
            name=self.name_edit.text().strip() or "Column",
            role=self.role_combo.currentData(),
            group_header=self.group_edit.text().strip(),
            subgroup_header=self.sub_edit.text().strip(),
            unit_level=self.unit_edit.text().strip(),
        )


class GroupedHeaderView(QHeaderView):
    """Two-tier horizontal header supporting merged multi-factor group spans."""

    TIER_HEIGHT = 24

    def __init__(self, parent=None) -> None:
        super().__init__(Qt.Horizontal, parent)
        self.setSectionsClickable(True)
        self.setDefaultAlignment(Qt.AlignCenter)

    def _has_group_headers(self) -> bool:
        model = self.model()
        if not isinstance(model, BioStatTableModel):
            return False
        cols = model.get_columns()
        return any(bool(c.group_header.strip()) for c in cols)

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        if self._has_group_headers():
            return QSize(base.width(), self.TIER_HEIGHT * 2 + 8)
        return QSize(base.width(), max(base.height(), 30))

    def paintEvent(self, event) -> None:
        model = self.model()
        if not isinstance(model, BioStatTableModel) or not self._has_group_headers():
            super().paintEvent(event)
            self._paint_role_bars(event)
            return

        painter = QPainter(self.viewport())
        cols = model.get_columns()
        n_cols = len(cols)
        total_h = self.height()
        top_h = self.TIER_HEIGHT
        bot_h = total_h - top_h

        # Top merged band for contiguous identical group_header spans
        i = 0
        while i < n_cols:
            grp = cols[i].group_header.strip()
            j = i + 1
            while j < n_cols and cols[j].group_header.strip() == grp and grp != "":
                j += 1
            x1 = self.sectionViewportPosition(i)
            x2 = self.sectionViewportPosition(j - 1) + self.sectionSize(j - 1)
            rect = QRect(x1, 0, x2 - x1, top_h)
            bg = QColor("#dbe8f4") if grp else QColor("#eef2f6")
            painter.fillRect(rect, bg)
            painter.setPen(QPen(QColor("#b8c8d8")))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            if grp:
                painter.setPen(QColor("#1e3f5c"))
                f = painter.font()
                f.setBold(True)
                painter.setFont(f)
                painter.drawText(rect, Qt.AlignCenter, grp)
            i = j

        # Bottom column-name band
        for c in range(n_cols):
            x = self.sectionViewportPosition(c)
            w = self.sectionSize(c)
            rect = QRect(x, top_h, w, bot_h)
            painter.fillRect(rect, QColor("#eef2f6"))
            painter.setPen(QPen(QColor("#c6d0db")))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            accent = QColor(ROLE_BADGE_COLORS.get(cols[c].role.value, "#64748b"))
            painter.fillRect(QRect(x, total_h - 4, w, 4), accent)
            painter.setPen(QColor("#1e293b"))
            f = painter.font()
            f.setBold(True)
            painter.setFont(f)
            painter.drawText(rect.adjusted(4, 0, -4, -4), Qt.AlignCenter, cols[c].name)

        painter.end()

    def _paint_role_bars(self, event) -> None:
        model = self.model()
        if not isinstance(model, BioStatTableModel):
            return
        cols = model.get_columns()
        painter = QPainter(self.viewport())
        h = self.height()
        for c, col in enumerate(cols):
            x = self.sectionViewportPosition(c)
            w = self.sectionSize(c)
            if x + w < 0 or x > self.viewport().width():
                continue
            accent = QColor(ROLE_BADGE_COLORS.get(col.role.value, "#64748b"))
            painter.fillRect(QRect(x + 1, h - 4, max(0, w - 2), 4), accent)
        painter.end()


class BioStatTableView(QTableView):
    """Spreadsheet view with Excel Ctrl+C / Ctrl+V, auto-expand, decimal locale, range analysis."""

    analyzeSelectionRequested = Signal(int, int, int, int)  # min_r, max_r, min_c, max_c
    headerLikeRowPasted = Signal(bool)
    statusHint = Signal(str)

    def __init__(self, editable: bool = True, parent=None) -> None:
        super().__init__(parent)
        self._editable = editable
        self.decimal_separator: str = "."
        header = GroupedHeaderView(self)
        self.setHorizontalHeader(header)
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        if editable:
            header.sectionDoubleClicked.connect(self._edit_column_dialog)
            header.customContextMenuRequested.connect(self._header_context_menu)

        self.setAlternatingRowColors(True)
        self.setSelectionMode(QTableView.ExtendedSelection)
        self.setSelectionBehavior(QTableView.SelectItems)
        self.horizontalHeader().setDefaultSectionSize(132)
        self.verticalHeader().setDefaultSectionSize(26)
        self.setCornerButtonEnabled(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        if editable:
            self.customContextMenuRequested.connect(self._body_context_menu)

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.Copy):
            self.copy_selection_to_clipboard()
            return
        if event.matches(QKeySequence.Paste) and self._editable:
            if event.modifiers() & Qt.ShiftModifier:
                self.paste_from_clipboard(with_headers=True)
            else:
                self.paste_from_clipboard(with_headers=False)
            return
        if event.matches(QKeySequence.Undo) and self._editable:
            m = self.model()
            if isinstance(m, BioStatTableModel):
                m.undo_stack.undo()
            return
        if event.matches(QKeySequence.Redo) and self._editable:
            m = self.model()
            if isinstance(m, BioStatTableModel):
                m.undo_stack.redo()
            return
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self._editable:
            self.clear_selection()
            return
        super().keyPressEvent(event)

    def copy_selection_to_clipboard(self) -> str:
        model = self.model()
        if not isinstance(model, BioStatTableModel):
            return ""
        indexes = self.selectedIndexes()
        if not indexes:
            return ""
        min_r = min(i.row() for i in indexes)
        max_r = max(i.row() for i in indexes)
        min_c = min(i.column() for i in indexes)
        max_c = max(i.column() for i in indexes)
        mat = model.slice_to_matrix(min_r, max_r, min_c, max_c)
        tsv = serialize_clipboard_tsv(mat)
        QApplication.clipboard().setText(tsv)
        return tsv

    def selection_bounds(self) -> tuple[int, int, int, int] | None:
        indexes = self.selectedIndexes()
        if not indexes:
            return None
        return (
            min(i.row() for i in indexes),
            max(i.row() for i in indexes),
            min(i.column() for i in indexes),
            max(i.column() for i in indexes),
        )

    def paste_from_clipboard(self, with_headers: bool = False, force_raw: bool = False) -> None:
        model = self.model()
        if not isinstance(model, BioStatTableModel) or not self._editable:
            return
        text = QApplication.clipboard().text()
        if not text:
            return
        if self.decimal_separator == "." and detect_decimal_comma_tokens(text) > 0:
            self.statusHint.emit(
                "Note: decimal-comma values detected (e.g. '1,28'). Switch toolbar 'Dec: ,' and re-paste to parse as numbers."
            )
        matrix = parse_clipboard_tsv(text, decimal_separator=self.decimal_separator)
        if not matrix:
            return
        cur = self.currentIndex()
        top_r = cur.row() if cur.isValid() else 0
        left_c = cur.column() if cur.isValid() else 0
        table_is_blank = all(v is None for r in model.get_rows() for v in r)
        auto_hdr = (not force_raw) and (
            with_headers or (((top_r == 0 and left_c == 0) or table_is_blank) and looks_like_header_row(matrix))
        )
        if auto_hdr:
            model.apply_paste_with_headers(matrix, label="Paste with headers")
            self.headerLikeRowPasted.emit(False)
            self.statusHint.emit(
                "Detected column headers in Row 1 and applied them automatically (Ctrl+Z to undo, or right-click → 'Paste raw' to keep in Row 1)."
            )
        else:
            model.apply_paste(top_r, left_c, matrix, label="Paste from Excel")
            self.headerLikeRowPasted.emit(looks_like_header_row(model.get_rows()))
            if (
                not force_raw
                and len(matrix) >= 2
                and len(matrix[0]) >= 3
                and isinstance(matrix[0][0], str)
                and all(isinstance(v, (int, float)) for v in matrix[0][1:] if v is not None)
            ):
                self.statusHint.emit(
                    "Column 1 contains row labels while values run horizontally — click 'Transpose' on the toolbar if your headers are in Column 1."
                )
        self.horizontalHeader().updateGeometry()
        self.horizontalHeader().viewport().update()

    def clear_selection(self) -> None:
        model = self.model()
        if not isinstance(model, BioStatTableModel) or not self._editable:
            return
        coords = [(i.row(), i.column()) for i in self.selectedIndexes()]
        model.clear_cells(coords)

    def _edit_column_dialog(self, col_idx: int) -> None:
        model = self.model()
        if not isinstance(model, BioStatTableModel):
            return
        cols = model.get_columns()
        if not (0 <= col_idx < len(cols)):
            return
        dlg = ColumnMetaDialog(cols[col_idx], self)
        if dlg.exec() == QDialog.Accepted:
            model.set_column_meta(col_idx, dlg.get_meta())
            self.horizontalHeader().updateGeometry()
            self.horizontalHeader().viewport().update()

    def _header_context_menu(self, pos) -> None:
        model = self.model()
        if not isinstance(model, BioStatTableModel):
            return
        col_idx = self.horizontalHeader().logicalIndexAt(pos)
        menu = QMenu(self)
        act_props = menu.addAction("Edit column name / role / merged header…")
        act_ins_l = menu.addAction("Insert column left")
        act_ins_r = menu.addAction("Insert column right")
        act_del = menu.addAction("Delete column")
        chosen = menu.exec(self.horizontalHeader().mapToGlobal(pos))
        if chosen == act_props and col_idx >= 0:
            self._edit_column_dialog(col_idx)
        elif chosen == act_ins_l and col_idx >= 0:
            model.insert_empty_column(col_idx)
        elif chosen == act_ins_r and col_idx >= 0:
            model.insert_empty_column(col_idx + 1)
        elif chosen == act_del and col_idx >= 0:
            model.delete_column(col_idx)

    def _body_context_menu(self, pos) -> None:
        model = self.model()
        if not isinstance(model, BioStatTableModel):
            return
        idx = self.indexAt(pos)
        menu = QMenu(self)
        act_copy = menu.addAction("Copy (Ctrl+C)")
        act_paste = menu.addAction("Paste from Excel (auto-headers, Ctrl+V)")
        act_paste_raw = menu.addAction("Paste raw (keep Row 1 as data)")
        act_paste_hdr = menu.addAction("Paste with headers (Ctrl+Shift+V)")
        act_promote = menu.addAction("Promote row 1 → column headers")
        act_clear = menu.addAction("Clear cells → Blank (Del)")
        menu.addSeparator()
        act_anl_sel = menu.addAction("Analyze selected range…")
        menu.addSeparator()
        act_ins_r = menu.addAction("Insert row below")
        act_del_r = menu.addAction("Delete row")
        chosen = menu.exec(self.viewport().mapToGlobal(pos))
        if chosen == act_copy:
            self.copy_selection_to_clipboard()
        elif chosen == act_paste:
            self.paste_from_clipboard(with_headers=False)
        elif chosen == act_paste_raw:
            self.paste_from_clipboard(with_headers=False, force_raw=True)
        elif chosen == act_paste_hdr:
            self.paste_from_clipboard(with_headers=True)
        elif chosen == act_promote:
            model.promote_first_row_to_headers()
            self.horizontalHeader().updateGeometry()
            self.horizontalHeader().viewport().update()
        elif chosen == act_clear:
            self.clear_selection()
        elif chosen == act_anl_sel:
            b = self.selection_bounds()
            if b:
                self.analyzeSelectionRequested.emit(*b)
        elif chosen == act_ins_r:
            model.insert_empty_row((idx.row() + 1) if idx.isValid() else None)
        elif chosen == act_del_r and idx.isValid():
            model.delete_row(idx.row())
