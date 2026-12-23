"""v0.2 usability audit: headers paste, decimal comma/dot, unequal N, 50k bulk paste, reopen persistence, range analysis, Prism .pzfx."""

from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from biostat_studio.core.database import BioStatDatabase
from biostat_studio.core.io_tabular import (
    detect_decimal_comma_tokens,
    looks_like_header_row,
    parse_clipboard_tsv,
)
from biostat_studio.core.models import AnalysisResult, AnalysisSpec, ColumnMeta, ColumnRole, GraphSpec, TableType
from biostat_studio.core.prism_pzfx import import_prism_pzfx
from biostat_studio.core.provenance import canonical_table_sha256
from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.table_model import BioStatTableModel


def test_paste_with_headers_and_unequal_n_and_single_undo() -> None:
    raw = "Control\tExendin-4\tISO\n1.00\t1.28\t1.72\n0.94\t\t1.68\n1.05\n"
    mat = parse_clipboard_tsv(raw, decimal_separator=".")
    assert looks_like_header_row(mat) is True
    assert mat[2] == [0.94, None, 1.68]
    assert mat[3] == [1.05, None, None]  # unequal-N padded with None, NEVER 0

    model = BioStatTableModel([ColumnMeta("C1"), ColumnMeta("C2")], [[None, None]])
    model.apply_paste_with_headers(mat)
    assert [c.name for c in model.get_columns()] == ["Control", "Exendin-4", "ISO"]
    assert model.rowCount() == 3
    assert model.get_raw_value(1, 1) is None

    model.undo_stack.undo()
    assert [c.name for c in model.get_columns()] == ["C1", "C2"]
    assert model.rowCount() == 1


def test_decimal_comma_detection_and_explicit_parsing() -> None:
    raw_eu = "1,00\t1,28\t0,00\n0,94\t\t1,72\n"
    assert detect_decimal_comma_tokens(raw_eu) == 5
    parsed_eu = parse_clipboard_tsv(raw_eu, decimal_separator=",")
    assert parsed_eu == [[1.0, 1.28, 0.0], [0.94, None, 1.72]]

    # Default dot mode must NOT silently rewrite decimal commas into floats
    parsed_dot = parse_clipboard_tsv(raw_eu, decimal_separator=".")
    assert parsed_dot[0][0] == "1,00"


def test_50k_row_bulk_paste_undo_redo_and_sqlite_save(tmp_path: Path) -> None:
    n_rows = 50_000
    lines = [f"M{r % 5}\t{r * 0.1:.2f}\t{0 if r % 11 == 0 else (r + 1) * 0.2:.2f}\t" for r in range(n_rows)]
    tsv = "\n".join(lines)

    t0 = time.perf_counter()
    mat = parse_clipboard_tsv(tsv)
    t_parse = (time.perf_counter() - t0) * 1000.0

    model = BioStatTableModel(
        [ColumnMeta("Animal", ColumnRole.SUBJECT), ColumnMeta("A"), ColumnMeta("B"), ColumnMeta("C")],
        [[None, None, None, None]],
    )
    t1 = time.perf_counter()
    model.apply_paste(0, 0, mat)
    t_paste = (time.perf_counter() - t1) * 1000.0
    assert model.rowCount() == n_rows
    assert model.get_raw_value(0, 2) == 0.0  # numeric zero preserved
    assert model.get_raw_value(0, 3) is None  # blank preserved

    t2 = time.perf_counter()
    model.undo_stack.undo()
    model.undo_stack.redo()
    t_undoredo = (time.perf_counter() - t2) * 1000.0
    assert model.rowCount() == n_rows

    t3 = time.perf_counter()
    with BioStatDatabase(tmp_path / "perf50k.sqlite") as db:
        pid = db.create_project("Perf")
        tbl = db.create_table(pid, "Big", TableType.NESTED, model.get_columns(), model.get_rows())
        reloaded = db.get_table(tbl.table_id)
    t_db = (time.perf_counter() - t3) * 1000.0
    assert reloaded.row_count == n_rows

    print(f"50k_PERF parse={t_parse:.0f}ms paste={t_paste:.0f}ms undo_redo={t_undoredo:.0f}ms sqlite={t_db:.0f}ms")
    assert t_paste < 5000.0
    assert t_db < 15000.0


def test_close_and_reopen_project_preserves_stale_and_snapshots(tmp_path: Path) -> None:
    db_file = tmp_path / "reopen.sqlite"
    with BioStatDatabase(db_file) as db:
        pid = db.create_project("Lab Study")
        cols = [ColumnMeta("Ctrl"), ColumnMeta("ISO")]
        tbl = db.create_table(pid, "Amp", TableType.COLUMN, cols, [[1.0, 2.0], [1.1, 2.2]])
        spec = db.save_analysis_spec(AnalysisSpec("", pid, tbl.table_id, "t-test", "ttest_independent", "python_scipy", {"value_col": "Value", "group_col": "Condition"}))
        db.record_analysis_run(AnalysisResult("r1", spec.analysis_id, tbl.table_id, 1, tbl.data_sha256, "ok", "python_scipy", "Py3.12", "ttest_independent", "2026-12-23T00:00:00Z", 2.0))
        db.save_graph(GraphSpec("", pid, tbl.table_id, spec.analysis_id, "Fig A", "grouped_scatter"))
        # Edit table -> becomes STALE
        db.update_table_data(tbl.table_id, cols, [[1.0, 2.5], [1.1, 2.2]])
        aid, tid = spec.analysis_id, tbl.table_id

    # Reopen from scratch
    with BioStatDatabase(db_file) as db2:
        assert len(db2.list_projects()) == 1
        assert db2.get_table(tid).revision == 2
        assert len(db2.list_snapshots(tid)) == 1
        assert db2.get_analysis_spec(aid)[1] is True  # STALE survived close/reopen!
        assert db2.list_graphs(db2.list_projects()[0]["project_id"])[0].is_stale is True


def test_selection_scoped_analysis_tracks_staleness_properly(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    win = MainWindow(db_path=tmp_path / "sel.sqlite")
    ca_tbl = win.db.list_tables(win.project_id)[0]
    win._load_table(ca_tbl["table_id"])
    spec = win.db.save_analysis_spec(
        AnalysisSpec(
            "",
            win.project_id,
            ca_tbl["table_id"],
            "Selection Welch",
            "ttest_independent",
            "python_scipy",
            {"value_col": "Value", "group_col": "Condition"},
            {"selection_bounds": [0, 3, 0, 1]},  # only first 4 rows, Control & Exendin-4
        )
    )
    win._execute_and_show(spec)
    res = win.db.get_latest_run(spec.analysis_id)
    assert res is not None and res.status == "ok" and res.is_stale is False
    assert res.provenance["selection_bounds"] == [0, 3, 0, 1]
    assert res.metrics["n_missing"] == 0  # missing Exendin row 5 was OUTSIDE selection!

    # Now edit table -> selection analysis MUST turn STALE
    win._load_table(ca_tbl["table_id"])
    win.sheet_model.setData(win.sheet_model.index(0, 0), "9.99")
    win._flush_active_table()
    assert win.db.get_latest_run(spec.analysis_id).is_stale is True
    win.close()


def test_prism_pzfx_read_only_importer(tmp_path: Path) -> None:
    xml_content = """<?xml version="1.0" encoding="UTF-8"?>
<GraphPadPrismFile PrismXMLVersion="5.00">
  <Table ID="Table0" TableType="OneWay">
    <Title>Ca2+ amplitude</Title>
    <RowTitlesColumn Width="81">
      <Subcolumn><d>C1</d><d>C2</d><d>C3</d></Subcolumn>
    </RowTitlesColumn>
    <YColumn Width="81" Decimals="2" Subcolumns="2">
      <Title>WT</Title>
      <Subcolumn><d>1.00</d><d/><d Excluded="1">9.99</d></Subcolumn>
      <Subcolumn><d>1.04</d><d>0</d><d>1.02</d></Subcolumn>
    </YColumn>
    <YColumn Width="81" Decimals="2" Subcolumns="1">
      <Title>TAC</Title>
      <Subcolumn><d>1.60</d><d>1.55</d><d>1.72</d></Subcolumn>
    </YColumn>
  </Table>
</GraphPadPrismFile>
"""
    p = tmp_path / "demo.pzfx"
    p.write_text(xml_content, encoding="utf-8")
    tables = import_prism_pzfx(p)
    assert len(tables) == 1
    pt = tables[0]
    assert pt.title == "Ca2+ amplitude"
    assert pt.table_type == TableType.COLUMN
    assert [c.name for c in pt.columns] == ["RowTitle", "WT_1", "WT_2", "TAC"]
    assert pt.columns[1].group_header == "WT" and pt.columns[2].group_header == "WT"
    assert pt.rows[1][1] is None  # empty <d/> stayed None, NEVER 0
    assert pt.rows[1][2] == 0     # real 0 preserved
    assert pt.rows[2][1] == 9.99  # Excluded cell RETAINED in raw storage
    assert pt.excluded_cells == [[2, 1]]  # AND explicitly flagged!
    assert "FLAGGED" in pt.note
