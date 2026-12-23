"""SQLite immutability, revision tracking, stale propagation, and export gates."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from biostat_studio.core.database import BioStatDatabase
from biostat_studio.core.models import (
    AnalysisResult,
    AnalysisSpec,
    ColumnMeta,
    ColumnRole,
    ExportBlockedError,
    GraphSpec,
    ImmutableSnapshotError,
    TableType,
)


def _make_sample_cols_rows():
    cols = [
        ColumnMeta("Control", ColumnRole.VALUE),
        ColumnMeta("Drug", ColumnRole.VALUE),
    ]
    rows = [[1.0, 2.0], [1.2, 2.4], [0.9, 2.1]]
    return cols, rows


def test_raw_snapshot_is_strictly_immutable(tmp_path: Path) -> None:
    db = BioStatDatabase(tmp_path / "proj.sqlite")
    try:
        pid = db.create_project("Test")
        cols, rows = _make_sample_cols_rows()
        tbl = db.create_table(pid, "T1", TableType.COLUMN, cols, rows, source_info="unit_test")
        snaps = db.list_snapshots(tbl.table_id)
        assert len(snaps) == 1
        snap_id = snaps[0]["snapshot_id"]

        with pytest.raises(ImmutableSnapshotError):
            db.attempt_mutate_snapshot(snap_id)

        with pytest.raises(sqlite3.IntegrityError):
            db.conn.execute("DELETE FROM table_snapshots WHERE snapshot_id=?", (snap_id,))
    finally:
        db.close()


def test_edit_marks_analysis_and_graph_stale_and_blocks_export(tmp_path: Path) -> None:
    db = BioStatDatabase(tmp_path / "proj.sqlite")
    try:
        pid = db.create_project("Test")
        cols, rows = _make_sample_cols_rows()
        tbl = db.create_table(pid, "T1", TableType.COLUMN, cols, rows)

        spec = db.save_analysis_spec(
            AnalysisSpec(
                analysis_id="",
                project_id=pid,
                table_id=tbl.table_id,
                name="t-test",
                method_id="ttest_independent",
                engine_id="python_scipy",
                role_mapping={"value_col": "Value", "group_col": "Condition"},
            )
        )
        # Cannot export before running
        with pytest.raises(ExportBlockedError):
            db.assert_exportable(spec.analysis_id)

        gp = db.save_graph(
            GraphSpec(
                graph_id="",
                project_id=pid,
                table_id=tbl.table_id,
                analysis_id=spec.analysis_id,
                name="Fig 1",
                graph_type="grouped_scatter",
            )
        )

        # Record valid run against current revision/hash
        run = AnalysisResult(
            run_id="run_1",
            analysis_id=spec.analysis_id,
            table_id=tbl.table_id,
            table_revision=tbl.revision,
            input_sha256=tbl.data_sha256,
            status="ok",
            engine_id="python_scipy",
            engine_version="Python 3.12",
            method_id="ttest_independent",
            timestamp_utc="2026-12-23T00:00:00Z",
            duration_ms=5.0,
        )
        db.record_analysis_run(run)
        assert db.assert_exportable(spec.analysis_id).is_stale is False
        assert db.list_graphs(pid)[0].is_stale is False

        # Edit table -> MUST bump revision and mark BOTH analysis and graph stale
        new_rows = [[1.0, 2.5], [1.2, 2.4], [0.9, 2.1]]
        updated = db.update_table_data(tbl.table_id, cols, new_rows, reason="cell_edit")
        assert updated.revision == 2
        assert updated.data_sha256 != tbl.data_sha256
        assert db.get_analysis_spec(spec.analysis_id)[1] is True
        assert db.list_graphs(pid)[0].is_stale is True

        with pytest.raises(ExportBlockedError, match="STALE"):
            db.assert_exportable(spec.analysis_id)

        # Original snapshot still holds 2.0 (untouched!)
        snap_id = db.list_snapshots(tbl.table_id)[0]["snapshot_id"]
        _, snap_rows, snap_sha = db.get_snapshot_data(snap_id)
        assert snap_rows[0][1] == 2.0
        assert snap_sha == tbl.data_sha256

        # Re-run clears stale state and restores exportability
        run2 = AnalysisResult(
            run_id="run_2",
            analysis_id=spec.analysis_id,
            table_id=tbl.table_id,
            table_revision=updated.revision,
            input_sha256=updated.data_sha256,
            status="ok",
            engine_id="python_scipy",
            engine_version="Python 3.12",
            method_id="ttest_independent",
            timestamp_utc="2026-12-23T00:01:00Z",
            duration_ms=4.0,
        )
        db.record_analysis_run(run2)
        assert db.assert_exportable(spec.analysis_id).run_id == "run_2"
        assert db.list_graphs(pid)[0].is_stale is False
    finally:
        db.close()
