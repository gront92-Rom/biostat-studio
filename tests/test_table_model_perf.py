"""Spreadsheet model tests: 50k-row scaling, Excel paste auto-expand, Undo/Redo, blank != 0."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt

from biostat_studio.core.models import ColumnMeta, ColumnRole
from biostat_studio.ui.table_model import BioStatTableModel


def test_bulk_paste_auto_expands_and_undoes_cleanly() -> None:
    cols = [ColumnMeta("Control", ColumnRole.VALUE), ColumnMeta("Drug", ColumnRole.VALUE)]
    rows = [[1.0, 2.0], [None, 0.0]]
    model = BioStatTableModel(cols, rows)

    # Paste 3×3 block starting at (1, 1) -> expands to 4 rows × 4 cols
    patch = [[10.0, 11.0, 12.0], [None, 0, 14.0], [15.0, 16.0, 17.0]]
    model.apply_paste(1, 1, patch)
    assert model.rowCount() == 4
    assert model.columnCount() == 4
    assert model.get_raw_value(2, 1) is None
    assert model.get_raw_value(2, 2) == 0

    # Undo restores exact 2×2 shape and values
    model.undo_stack.undo()
    assert model.rowCount() == 2
    assert model.columnCount() == 2
    assert model.get_raw_value(1, 0) is None
    assert model.get_raw_value(1, 1) == 0.0

    # Redo reapplies exact expansion
    model.undo_stack.redo()
    assert model.rowCount() == 4
    assert model.columnCount() == 4
    assert model.get_raw_value(3, 3) == 17.0


def test_clear_cells_sets_none_never_zero() -> None:
    cols = [ColumnMeta("A", ColumnRole.VALUE), ColumnMeta("B", ColumnRole.VALUE)]
    rows = [[1.5, 0], [2.5, 3.5]]
    model = BioStatTableModel(cols, rows)
    model.clear_cells([(0, 0), (1, 1)])
    assert model.get_raw_value(0, 0) is None
    assert model.get_raw_value(0, 1) == 0  # untouched real zero
    assert model.get_raw_value(1, 1) is None
    assert model.data(model.index(0, 0), Qt.DisplayRole) == ""
    assert model.data(model.index(0, 1), Qt.DisplayRole) == "0"


def test_50k_row_model_performance() -> None:
    n_rows = 50_000
    cols = [ColumnMeta(f"C{i}", ColumnRole.VALUE) for i in range(6)]
    rows = [[float(r + c) if (r + c) % 10 != 0 else None for c in range(6)] for r in range(n_rows)]

    t0 = time.perf_counter()
    model = BioStatTableModel(cols, rows)
    for r in range(0, n_rows, 50):
        _ = model.data(model.index(r, r % 6), Qt.DisplayRole)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert model.rowCount() == n_rows
    assert model.columnCount() == 6
    assert elapsed_ms < 2500.0, f"50k model init/read too slow: {elapsed_ms:.1f} ms"
