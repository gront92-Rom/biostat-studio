"""High-performance QAbstractTableModel + QUndoCommand stack for BioStat Studio.

Guarantees:
- Scales smoothly to 50,000+ rows (virtualized QTableView model).
- Empty cells are ALWAYS `None` — never silently converted to `0`.
- Full Undo/Redo for edits, Excel bulk paste (including auto-expand), clear,
  header changes, and transpose.
"""

from __future__ import annotations

import copy
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QUndoCommand, QUndoStack

from biostat_studio.core.io_tabular import (
    format_cell_for_display,
    infer_column_roles,
    parse_cell_value,
)
from biostat_studio.core.models import ColumnMeta, ColumnRole, TableType


def _clone_cols(cols: list[ColumnMeta]) -> list[ColumnMeta]:
    return [ColumnMeta.from_dict(c.to_dict()) for c in cols]


def _clone_rows(rows: list[list[Any]]) -> list[list[Any]]:
    return [list(r) for r in rows]


class CellEditCommand(QUndoCommand):
    def __init__(self, model: BioStatTableModel, row: int, col: int, old_val: Any, new_val: Any) -> None:
        super().__init__(f"Edit R{row + 1}C{col + 1}")
        self.model = model
        self.row = row
        self.col = col
        self.old_val = old_val
        self.new_val = new_val

    def redo(self) -> None:
        self.model._apply_single(self.row, self.col, self.new_val)

    def undo(self) -> None:
        self.model._apply_single(self.row, self.col, self.old_val)


class BulkPatchCommand(QUndoCommand):
    """Undoable rectangular paste / clear / auto-expand operation."""

    def __init__(
        self,
        model: BioStatTableModel,
        top_row: int,
        left_col: int,
        patch: list[list[Any]],
        label: str = "Paste block",
    ) -> None:
        super().__init__(label)
        self.model = model
        self.top_row = top_row
        self.left_col = left_col
        self.patch = [list(r) for r in patch]
        self.prev_n_rows = len(model._rows)
        self.prev_n_cols = len(model._columns)
        self.prev_vals: list[list[Any]] = []
        for dr, prow in enumerate(patch):
            rr = top_row + dr
            saved: list[Any] = []
            for dc in range(len(prow)):
                cc = left_col + dc
                if rr < self.prev_n_rows and cc < self.prev_n_cols:
                    saved.append(model._rows[rr][cc])
                else:
                    saved.append(None)
            self.prev_vals.append(saved)

    def redo(self) -> None:
        if not self.patch:
            return
        need_rows = self.top_row + len(self.patch)
        need_cols = self.left_col + max(len(r) for r in self.patch)
        self.model._ensure_shape(need_rows, need_cols)
        for dr, prow in enumerate(self.patch):
            rr = self.top_row + dr
            for dc, val in enumerate(prow):
                self.model._rows[rr][self.left_col + dc] = val
        br = self.model.index(need_rows - 1, need_cols - 1)
        tl = self.model.index(self.top_row, self.left_col)
        self.model.dataChanged.emit(tl, br, [Qt.DisplayRole, Qt.EditRole, Qt.BackgroundRole])
        self.model.tableMutated.emit(self.text())

    def undo(self) -> None:
        for dr, srow in enumerate(self.prev_vals):
            rr = self.top_row + dr
            if rr < self.prev_n_rows:
                for dc, val in enumerate(srow):
                    cc = self.left_col + dc
                    if cc < self.prev_n_cols:
                        self.model._rows[rr][cc] = val
        self.model._shrink_shape(self.prev_n_rows, self.prev_n_cols)
        if self.model._rows and self.model._columns:
            tl = self.model.index(self.top_row, self.left_col)
            br = self.model.index(
                min(self.top_row + len(self.prev_vals) - 1, len(self.model._rows) - 1),
                min(self.left_col + (max((len(r) for r in self.prev_vals), default=1) - 1), len(self.model._columns) - 1),
            )
            self.model.dataChanged.emit(tl, br, [Qt.DisplayRole, Qt.EditRole, Qt.BackgroundRole])
        self.model.tableMutated.emit(f"Undo: {self.text()}")


class ReplaceTableCommand(QUndoCommand):
    """Undoable full-table replacement preserving/remapping excluded-cell flags."""

    def __init__(
        self,
        model: BioStatTableModel,
        new_cols: list[ColumnMeta],
        new_rows: list[list[Any]],
        label: str,
        new_excluded: set[tuple[int, int]] | None = None,
    ) -> None:
        super().__init__(label)
        self.model = model
        self.old_cols = _clone_cols(model._columns)
        self.old_rows = _clone_rows(model._rows)
        self.old_excluded = set(model._excluded)
        self.new_cols = _clone_cols(new_cols)
        self.new_rows = _clone_rows(new_rows)
        self.new_excluded = set(model._excluded) if new_excluded is None else set(new_excluded)

    def redo(self) -> None:
        self.model._replace_all(self.new_cols, self.new_rows, self.text(), self.new_excluded)

    def undo(self) -> None:
        self.model._replace_all(self.old_cols, self.old_rows, f"Undo: {self.text()}", self.old_excluded)


class BioStatTableModel(QAbstractTableModel):
    """Virtualized table model supporting 50k+ rows, blank!=0, and QUndoStack."""

    tableMutated = Signal(str)

    def __init__(
        self,
        columns: list[ColumnMeta] | None = None,
        rows: list[list[Any]] | None = None,
        editable: bool = True,
        undo_stack: QUndoStack | None = None,
        parent: Any = None,
    ) -> None:
        super().__init__(parent)
        self._columns: list[ColumnMeta] = _clone_cols(columns or [])
        self._rows: list[list[Any]] = _clone_rows(rows or [])
        self._excluded: set[tuple[int, int]] = set()
        self._editable = editable
        self.table_type: TableType | None = None
        self.undo_stack = undo_stack if undo_stack is not None else QUndoStack(self)
        self._normalize_rect()

    def _normalize_rect(self) -> None:
        n_cols = len(self._columns)
        for r in self._rows:
            if len(r) < n_cols:
                r.extend([None] * (n_cols - len(r)))
            elif len(r) > n_cols:
                del r[n_cols:]

    # ── Qt required overrides ─────────────────────────────────────────────
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._columns)

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:
        if not index.isValid():
            return Qt.NoItemFlags
        base = Qt.ItemIsSelectable | Qt.ItemIsEnabled
        return (base | Qt.ItemIsEditable) if self._editable else base

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid():
            return None
        r, c = index.row(), index.column()
        if r < 0 or r >= len(self._rows) or c < 0 or c >= len(self._columns):
            return None
        val = self._rows[r][c]
        if role == Qt.DisplayRole:
            return format_cell_for_display(val)
        if role == Qt.EditRole:
            return "" if val is None else (repr(val) if isinstance(val, float) else str(val))
        if role == Qt.TextAlignmentRole:
            if isinstance(val, (int, float)):
                return int(Qt.AlignRight | Qt.AlignVCenter)
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role == Qt.ForegroundRole:
            if (r, c) in self._excluded:
                return QBrush(QColor("#991b1b"))
            return QBrush(QColor("#16202a"))
        if role == Qt.BackgroundRole:
            if (r, c) in self._excluded:
                return QBrush(QColor("#fce8e6"))
            col_role = self._columns[c].role
            if val is None and col_role == ColumnRole.VALUE:
                return QBrush(QColor("#fbfcfe"))
            if col_role == ColumnRole.SUBJECT:
                return QBrush(QColor("#fffaf0"))
            if col_role == ColumnRole.SUBUNIT:
                return QBrush(QColor("#faf5ff"))
            if col_role in (ColumnRole.GROUP, ColumnRole.FACTOR):
                return QBrush(QColor("#f3f8fc"))
        if role == Qt.ToolTipRole:
            if (r, c) in self._excluded:
                return "Flagged EXCLUDED (e.g. from Prism import) — raw value preserved; excluded from analysis pending explicit review."
            if val is None:
                return "Missing value (kept as NULL — never converted to 0)"
            if isinstance(val, (int, float)) and val == 0:
                return "Numeric zero (0)"
        return None

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole) -> Any:
        if orientation == Qt.Horizontal:
            if 0 <= section < len(self._columns):
                col = self._columns[section]
                if role == Qt.DisplayRole:
                    return col.name
                if role == Qt.ToolTipRole:
                    grp = f"Group header: {col.group_header}\n" if col.group_header else ""
                    sub = f"Subgroup: {col.subgroup_header}\n" if col.subgroup_header else ""
                    return f"{col.name}\n{grp}{sub}Role: {col.role.value}\nDouble-click or right-click to edit"
        else:
            if role == Qt.DisplayRole:
                return str(section + 1)
        return None

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.EditRole) -> bool:
        if not self._editable or not index.isValid() or role != Qt.EditRole:
            return False
        parsed = parse_cell_value(value)
        old = self._rows[index.row()][index.column()]
        if old == parsed and type(old) is type(parsed):
            return False
        self.undo_stack.push(CellEditCommand(self, index.row(), index.column(), old, parsed))
        return True

    # ── Public helpers ────────────────────────────────────────────────────
    def get_columns(self) -> list[ColumnMeta]:
        return _clone_cols(self._columns)

    def get_rows(self) -> list[list[Any]]:
        return _clone_rows(self._rows)

    def get_raw_value(self, row: int, col: int) -> Any:
        return self._rows[row][col]

    def load_table(
        self,
        columns: list[ColumnMeta],
        rows: list[list[Any]],
        clear_undo: bool = True,
        excluded_cells: list[list[int]] | None = None,
        table_type: TableType | None = None,
    ) -> None:
        self.beginResetModel()
        self._columns = _clone_cols(columns)
        self._rows = _clone_rows(rows)
        self._excluded = {(int(r), int(c)) for r, c in (excluded_cells or [])}
        self.table_type = table_type
        self._normalize_rect()
        self.endResetModel()
        if clear_undo:
            self.undo_stack.clear()

    def get_excluded_cells(self) -> list[list[int]]:
        return sorted([r, c] for r, c in self._excluded)

    def set_excluded_cells(self, excluded_cells: list[list[int]]) -> None:
        self._excluded = {(int(r), int(c)) for r, c in excluded_cells}
        if self._rows and self._columns:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._rows) - 1, len(self._columns) - 1),
                [Qt.BackgroundRole, Qt.ToolTipRole],
            )
        self.tableMutated.emit("Update excluded flags")

    def apply_paste(self, top_row: int, left_col: int, matrix: list[list[Any]], label: str = "Paste from Excel") -> None:
        if not self._editable or not matrix:
            return
        self.undo_stack.push(BulkPatchCommand(self, top_row, left_col, matrix, label=label))

    def apply_paste_with_headers(self, matrix: list[list[Any]], label: str = "Paste with headers") -> None:
        """Promote matrix[0] to column headers and write matrix[1:] as data in ONE Undo step."""
        if not self._editable or not matrix:
            return
        raw_hdr = matrix[0]
        body = [list(r) for r in matrix[1:]]
        n_cols = max(len(raw_hdr), max((len(r) for r in body), default=0))
        col_names: list[str] = []
        seen: dict[str, int] = {}
        for i in range(n_cols):
            val = raw_hdr[i] if i < len(raw_hdr) else None
            base = str(val).strip() if val is not None and str(val).strip() != "" else f"Col_{i + 1}"
            cnt = seen.get(base, 0)
            seen[base] = cnt + 1
            col_names.append(base if cnt == 0 else f"{base}_{cnt + 1}")
        for r in body:
            if len(r) < n_cols:
                r.extend([None] * (n_cols - len(r)))
        inferred = infer_column_roles(col_names, body, table_type=self.table_type, prev_cols=self._columns)
        if (
            n_cols >= 2
            and (len(raw_hdr) == 0 or raw_hdr[0] is None or str(raw_hdr[0]).strip() == "")
            and inferred[0] in (ColumnRole.LABEL, ColumnRole.SUBJECT, ColumnRole.SUBUNIT)
            and "Row_Label" not in col_names[1:]
        ):
            col_names[0] = "Row_Label"
        new_cols = [ColumnMeta(name=cname, role=role) for cname, role in zip(col_names, inferred)]
        self.undo_stack.push(ReplaceTableCommand(self, new_cols, body, label, new_excluded=set()))

    def promote_first_row_to_headers(self) -> None:
        if not self._editable or not self._rows:
            return
        mat = [self._rows[0], *self._rows[1:]]
        self.apply_paste_with_headers(mat, label="Promote row 1 to headers")

    def clear_cells(self, coords: list[tuple[int, int]]) -> None:
        if not self._editable or not coords:
            return
        min_r = min(r for r, _ in coords)
        max_r = max(r for r, _ in coords)
        min_c = min(c for _, c in coords)
        max_c = max(c for _, c in coords)
        coord_set = set(coords)
        patch: list[list[Any]] = []
        for rr in range(min_r, max_r + 1):
            prow = [None if (rr, cc) in coord_set else self._rows[rr][cc] for cc in range(min_c, max_c + 1)]
            patch.append(prow)
        self.undo_stack.push(BulkPatchCommand(self, min_r, min_c, patch, label="Clear selection"))

    def set_column_meta(self, col_idx: int, meta: ColumnMeta) -> None:
        if not self._editable or not (0 <= col_idx < len(self._columns)):
            return
        new_cols = _clone_cols(self._columns)
        new_cols[col_idx] = ColumnMeta.from_dict(meta.to_dict())
        self.undo_stack.push(ReplaceTableCommand(self, new_cols, self._rows, f"Update column '{meta.name}'"))

    def insert_empty_row(self, at_row: int | None = None) -> None:
        if not self._editable:
            return
        idx = len(self._rows) if at_row is None else max(0, min(at_row, len(self._rows)))
        new_rows = _clone_rows(self._rows)
        new_rows.insert(idx, [None] * len(self._columns))
        new_excl = {(r + 1 if r >= idx else r, c) for r, c in self._excluded}
        self.undo_stack.push(ReplaceTableCommand(self, self._columns, new_rows, "Insert row", new_excluded=new_excl))

    def delete_row(self, row_idx: int) -> None:
        if not self._editable or not (0 <= row_idx < len(self._rows)):
            return
        new_rows = _clone_rows(self._rows)
        new_rows.pop(row_idx)
        new_excl = {(r - 1 if r > row_idx else r, c) for r, c in self._excluded if r != row_idx}
        self.undo_stack.push(ReplaceTableCommand(self, self._columns, new_rows, "Delete row", new_excluded=new_excl))

    def insert_empty_column(self, at_col: int | None = None, name: str | None = None) -> None:
        if not self._editable:
            return
        idx = len(self._columns) if at_col is None else max(0, min(at_col, len(self._columns)))
        new_cols = _clone_cols(self._columns)
        cname = name or f"Col_{len(new_cols) + 1}"
        new_cols.insert(idx, ColumnMeta(name=cname, role=ColumnRole.VALUE))
        new_rows = _clone_rows(self._rows)
        for r in new_rows:
            r.insert(idx, None)
        new_excl = {(r, c + 1 if c >= idx else c) for r, c in self._excluded}
        self.undo_stack.push(ReplaceTableCommand(self, new_cols, new_rows, f"Insert column '{cname}'", new_excluded=new_excl))

    def delete_column(self, col_idx: int) -> None:
        if not self._editable or len(self._columns) <= 1 or not (0 <= col_idx < len(self._columns)):
            return
        new_cols = _clone_cols(self._columns)
        removed = new_cols.pop(col_idx)
        new_rows = _clone_rows(self._rows)
        for r in new_rows:
            if col_idx < len(r):
                r.pop(col_idx)
        new_excl = {(r, c - 1 if c > col_idx else c) for r, c in self._excluded if c != col_idx}
        self.undo_stack.push(ReplaceTableCommand(self, new_cols, new_rows, f"Delete column '{removed.name}'", new_excluded=new_excl))

    def replace_all(
        self,
        new_cols: list[ColumnMeta],
        new_rows: list[list[Any]],
        label: str,
        new_excluded: set[tuple[int, int]] | None = None,
    ) -> None:
        if not self._editable:
            return
        self.undo_stack.push(ReplaceTableCommand(self, new_cols, new_rows, label, new_excluded=new_excluded))

    def slice_to_matrix(self, min_r: int, max_r: int, min_c: int, max_c: int) -> list[list[Any]]:
        out: list[list[Any]] = []
        for r in range(min_r, min(max_r + 1, len(self._rows))):
            out.append([self._rows[r][c] for c in range(min_c, min(max_c + 1, len(self._columns)))])
        return out

    def slice_to_subtable(
        self,
        min_r: int,
        max_r: int,
        min_c: int,
        max_c: int,
        auto_attach_ids: bool = True,
    ) -> tuple[list[ColumnMeta], list[list[Any]], list[str]]:
        """Extract an arbitrary rectangular selection for scoped analysis.

        CRITICAL SCIENTIFIC GUARD: If `auto_attach_ids=True`, any SUBJECT, SUBUNIT,
        OFFSET, or LABEL column outside `[min_c..max_c]` is automatically carried
        along for rows `[min_r..max_r]` so biological unit IDs are NEVER lost.
        """
        hi_c = min(max_c + 1, len(self._columns))
        hi_r = min(max_r + 1, len(self._rows))
        selected_indices = list(range(min_c, hi_c))
        auto_attached: list[str] = []
        id_roles = (ColumnRole.SUBJECT, ColumnRole.SUBUNIT, ColumnRole.OFFSET, ColumnRole.LABEL)
        if auto_attach_ids:
            prefix_idx: list[int] = []
            for idx, col in enumerate(self._columns):
                if idx not in selected_indices and col.role in id_roles:
                    prefix_idx.append(idx)
                    auto_attached.append(col.name)
            keep_indices = prefix_idx + selected_indices
        else:
            keep_indices = selected_indices
        sub_cols = [ColumnMeta.from_dict(self._columns[c].to_dict()) for c in keep_indices]
        sub_rows = [
            [None if (r, c) in self._excluded else self._rows[r][c] for c in keep_indices]
            for r in range(min_r, hi_r)
        ]
        return sub_cols, sub_rows, auto_attached

    # ── Internal mutators used by QUndoCommand ────────────────────────────
    def _apply_single(self, row: int, col: int, val: Any) -> None:
        self._rows[row][col] = val
        idx = self.index(row, col)
        self.dataChanged.emit(idx, idx, [Qt.DisplayRole, Qt.EditRole, Qt.BackgroundRole])
        self.tableMutated.emit(f"Edit R{row + 1}C{col + 1}")

    def _ensure_shape(self, need_rows: int, need_cols: int) -> None:
        cur_cols = len(self._columns)
        if need_cols > cur_cols:
            self.beginInsertColumns(QModelIndex(), cur_cols, need_cols - 1)
            for c in range(cur_cols, need_cols):
                self._columns.append(ColumnMeta(name=f"Col_{c + 1}", role=ColumnRole.VALUE))
            for r in self._rows:
                r.extend([None] * (need_cols - cur_cols))
            self.endInsertColumns()

        cur_rows = len(self._rows)
        if need_rows > cur_rows:
            self.beginInsertRows(QModelIndex(), cur_rows, need_rows - 1)
            total_c = len(self._columns)
            for _ in range(need_rows - cur_rows):
                self._rows.append([None] * total_c)
            self.endInsertRows()

    def _shrink_shape(self, target_rows: int, target_cols: int) -> None:
        cur_rows = len(self._rows)
        if cur_rows > target_rows:
            self.beginRemoveRows(QModelIndex(), target_rows, cur_rows - 1)
            del self._rows[target_rows:]
            self.endRemoveRows()

        cur_cols = len(self._columns)
        if cur_cols > target_cols:
            self.beginRemoveColumns(QModelIndex(), target_cols, cur_cols - 1)
            del self._columns[target_cols:]
            for r in self._rows:
                del r[target_cols:]
            self.endRemoveColumns()

    def _replace_all(
        self,
        cols: list[ColumnMeta],
        rows: list[list[Any]],
        label: str,
        excluded: set[tuple[int, int]] | None = None,
    ) -> None:
        self.beginResetModel()
        self._columns = copy.deepcopy(cols)
        self._rows = _clone_rows(rows)
        if excluded is not None:
            self._excluded = set(excluded)
        self._normalize_rect()
        self.endResetModel()
        self.tableMutated.emit(label)
