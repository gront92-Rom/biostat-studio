"""SQLite project store with immutable raw snapshots and automatic stale propagation.

Guarantees:
- `table_snapshots` rows are strictly immutable (enforced by SQLite BEFORE UPDATE / DELETE triggers).
- Every edit increments `tables.revision`, records a revision entry, and marks all
  linked `analyses` and `graphs` as `is_stale = 1`.
- Export gates refuse stale or errored runs (`ExportBlockedError`).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from biostat_studio.core.models import (
    AnalysisResult,
    AnalysisSpec,
    ColumnMeta,
    ExportBlockedError,
    GraphSpec,
    ImmutableSnapshotError,
    TableData,
    TableType,
    ViewMode,
)
from biostat_studio.core.provenance import canonical_table_sha256, utc_now_iso


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS projects (
    project_id   TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    notes        TEXT NOT NULL DEFAULT '',
    created_utc  TEXT NOT NULL,
    updated_utc  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tables (
    table_id      TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    table_type    TEXT NOT NULL,
    columns_json  TEXT NOT NULL,
    rows_json     TEXT NOT NULL,
    revision      INTEGER NOT NULL DEFAULT 1,
    data_sha256   TEXT NOT NULL,
    notes         TEXT NOT NULL DEFAULT '',
    source_view   TEXT NOT NULL DEFAULT 'spreadsheet',
    created_utc   TEXT NOT NULL,
    updated_utc   TEXT NOT NULL
);

-- Strictly immutable raw / import snapshots (cannot be updated or deleted).
CREATE TABLE IF NOT EXISTS table_snapshots (
    snapshot_id     TEXT PRIMARY KEY,
    table_id        TEXT NOT NULL REFERENCES tables(table_id),
    snapshot_label  TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    columns_json    TEXT NOT NULL,
    rows_json       TEXT NOT NULL,
    data_sha256     TEXT NOT NULL,
    source_info     TEXT NOT NULL DEFAULT '',
    created_utc     TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_snapshots_no_update
BEFORE UPDATE ON table_snapshots
BEGIN
    SELECT RAISE(ABORT, 'table_snapshots is immutable: raw data cannot be overwritten');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshots_no_delete
BEFORE DELETE ON table_snapshots
BEGIN
    SELECT RAISE(ABORT, 'table_snapshots is immutable: raw data cannot be deleted');
END;

CREATE TABLE IF NOT EXISTS table_revisions (
    revision_id    TEXT PRIMARY KEY,
    table_id       TEXT NOT NULL REFERENCES tables(table_id) ON DELETE CASCADE,
    revision       INTEGER NOT NULL,
    data_sha256    TEXT NOT NULL,
    reason         TEXT NOT NULL DEFAULT 'edit',
    created_utc    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS analyses (
    analysis_id        TEXT PRIMARY KEY,
    project_id         TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    table_id           TEXT NOT NULL REFERENCES tables(table_id) ON DELETE CASCADE,
    name               TEXT NOT NULL,
    method_id          TEXT NOT NULL,
    engine_id          TEXT NOT NULL,
    role_mapping_json  TEXT NOT NULL,
    options_json       TEXT NOT NULL,
    is_stale           INTEGER NOT NULL DEFAULT 0,
    latest_run_id      TEXT,
    created_utc        TEXT NOT NULL,
    updated_utc        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS analysis_runs (
    run_id                TEXT PRIMARY KEY,
    analysis_id           TEXT NOT NULL REFERENCES analyses(analysis_id) ON DELETE CASCADE,
    table_id              TEXT NOT NULL REFERENCES tables(table_id) ON DELETE CASCADE,
    table_revision        INTEGER NOT NULL,
    input_sha256          TEXT NOT NULL,
    status                TEXT NOT NULL,
    engine_id             TEXT NOT NULL,
    engine_version        TEXT NOT NULL,
    method_id             TEXT NOT NULL,
    error_code            TEXT NOT NULL DEFAULT '',
    error_message         TEXT NOT NULL DEFAULT '',
    result_json           TEXT NOT NULL,
    generated_script_lang TEXT NOT NULL DEFAULT '',
    generated_script      TEXT NOT NULL DEFAULT '',
    methods_text_ru       TEXT NOT NULL DEFAULT '',
    methods_text_en       TEXT NOT NULL DEFAULT '',
    validated_status      TEXT NOT NULL DEFAULT 'unvalidated',
    duration_ms           REAL NOT NULL DEFAULT 0.0,
    created_utc           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS graphs (
    graph_id      TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    table_id      TEXT NOT NULL REFERENCES tables(table_id) ON DELETE CASCADE,
    analysis_id   TEXT REFERENCES analyses(analysis_id) ON DELETE SET NULL,
    name          TEXT NOT NULL,
    graph_type    TEXT NOT NULL,
    options_json  TEXT NOT NULL,
    is_stale      INTEGER NOT NULL DEFAULT 0,
    created_utc   TEXT NOT NULL,
    updated_utc   TEXT NOT NULL
);
"""


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class BioStatDatabase:
    """Thread-safe-per-call SQLite repository for BioStat Studio projects."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA_SQL)
        # Non-destructive schema migrations (v0.3 excluded_json, v0.4 is_archived)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(tables)").fetchall()}
        if "excluded_json" not in cols:
            self.conn.execute("ALTER TABLE tables ADD COLUMN excluded_json TEXT NOT NULL DEFAULT '[]'")
        if "is_archived" not in cols:
            self.conn.execute("ALTER TABLE tables ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> BioStatDatabase:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ── Projects ──────────────────────────────────────────────────────────
    def create_project(self, name: str, notes: str = "") -> str:
        pid = _uid("prj")
        now = utc_now_iso()
        self.conn.execute(
            "INSERT INTO projects(project_id, name, notes, created_utc, updated_utc) VALUES (?,?,?,?,?)",
            (pid, name, notes, now, now),
        )
        self.conn.commit()
        return pid

    def list_projects(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM projects ORDER BY updated_utc DESC").fetchall()
        return [dict(r) for r in rows]

    # ── Tables + Immutable Snapshots ──────────────────────────────────────
    def create_table(
        self,
        project_id: str,
        name: str,
        table_type: TableType,
        columns: list[ColumnMeta],
        rows: list[list[Any]],
        notes: str = "",
        source_info: str = "created_in_app",
        source_view: ViewMode = ViewMode.SPREADSHEET,
        excluded_cells: list[list[int]] | None = None,
    ) -> TableData:
        tid = _uid("tbl")
        now = utc_now_iso()
        excl = list(excluded_cells or [])
        sha = canonical_table_sha256(columns, rows)
        cols_json = json.dumps([c.to_dict() for c in columns], ensure_ascii=False)
        rows_json = json.dumps(rows, ensure_ascii=False)
        excl_json = json.dumps(excl)

        with self.conn:
            self.conn.execute(
                """INSERT INTO tables
                   (table_id, project_id, name, table_type, columns_json, rows_json,
                    revision, data_sha256, notes, source_view, excluded_json, created_utc, updated_utc)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (tid, project_id, name, table_type.value, cols_json, rows_json, 1, sha, notes, source_view.value, excl_json, now, now),
            )
            self.conn.execute(
                """INSERT INTO table_snapshots
                   (snapshot_id, table_id, snapshot_label, revision, columns_json, rows_json,
                    data_sha256, source_info, created_utc)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (_uid("snp"), tid, "initial_raw", 1, cols_json, rows_json, sha, source_info, now),
            )
            self.conn.execute(
                """INSERT INTO table_revisions
                   (revision_id, table_id, revision, data_sha256, reason, created_utc)
                   VALUES (?,?,?,?,?,?)""",
                (_uid("rev"), tid, 1, sha, source_info, now),
            )
            self.conn.execute("UPDATE projects SET updated_utc=? WHERE project_id=?", (now, project_id))

        return TableData(
            table_id=tid,
            project_id=project_id,
            name=name,
            table_type=table_type,
            columns=columns,
            rows=rows,
            revision=1,
            data_sha256=sha,
            notes=notes,
            source_view=source_view,
            excluded_cells=excl,
        )

    def get_table(self, table_id: str) -> TableData:
        r = self.conn.execute("SELECT * FROM tables WHERE table_id=?", (table_id,)).fetchone()
        if not r:
            raise KeyError(f"Table not found: {table_id}")
        excl_raw = r["excluded_json"] if "excluded_json" in r.keys() else "[]"
        return TableData(
            table_id=r["table_id"],
            project_id=r["project_id"],
            name=r["name"],
            table_type=TableType(r["table_type"]),
            columns=[ColumnMeta.from_dict(d) for d in json.loads(r["columns_json"])],
            rows=json.loads(r["rows_json"]),
            revision=int(r["revision"]),
            data_sha256=r["data_sha256"],
            notes=r["notes"],
            source_view=ViewMode(r["source_view"]),
            excluded_cells=json.loads(excl_raw or "[]"),
        )

    def list_tables(self, project_id: str, include_archived: bool = False) -> list[dict[str, Any]]:
        if include_archived:
            rows = self.conn.execute(
                "SELECT table_id, name, table_type, revision, data_sha256, updated_utc, is_archived FROM tables WHERE project_id=? ORDER BY created_utc ASC",
                (project_id,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT table_id, name, table_type, revision, data_sha256, updated_utc, is_archived FROM tables WHERE project_id=? AND is_archived=0 ORDER BY created_utc ASC",
                (project_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_table_data(
        self,
        table_id: str,
        columns: list[ColumnMeta],
        rows: list[list[Any]],
        reason: str = "cell_edit",
        excluded_cells: list[list[int]] | None = None,
    ) -> TableData:
        """Save a new table revision and mark ALL dependent analyses & graphs stale."""
        existing = self.get_table(table_id)
        excl = existing.excluded_cells if excluded_cells is None else list(excluded_cells)
        sha = canonical_table_sha256(columns, rows)
        if sha == existing.data_sha256 and excl == existing.excluded_cells:
            return existing

        new_rev = existing.revision + 1
        now = utc_now_iso()
        cols_json = json.dumps([c.to_dict() for c in columns], ensure_ascii=False)
        rows_json = json.dumps(rows, ensure_ascii=False)
        excl_json = json.dumps(excl)

        with self.conn:
            self.conn.execute(
                """UPDATE tables
                   SET columns_json=?, rows_json=?, revision=?, data_sha256=?, excluded_json=?, updated_utc=?
                   WHERE table_id=?""",
                (cols_json, rows_json, new_rev, sha, excl_json, now, table_id),
            )
            self.conn.execute(
                """INSERT INTO table_revisions
                   (revision_id, table_id, revision, data_sha256, reason, created_utc)
                   VALUES (?,?,?,?,?,?)""",
                (_uid("rev"), table_id, new_rev, sha, reason, now),
            )
            # Propagate stale flag to all downstream analyses & graphs
            self.conn.execute(
                "UPDATE analyses SET is_stale=1, updated_utc=? WHERE table_id=?",
                (now, table_id),
            )
            self.conn.execute(
                "UPDATE graphs SET is_stale=1, updated_utc=? WHERE table_id=?",
                (now, table_id),
            )
            self.conn.execute("UPDATE projects SET updated_utc=? WHERE project_id=?", (now, existing.project_id))

        return TableData(
            table_id=table_id,
            project_id=existing.project_id,
            name=existing.name,
            table_type=existing.table_type,
            columns=columns,
            rows=rows,
            revision=new_rev,
            data_sha256=sha,
            notes=existing.notes,
            source_view=existing.source_view,
            excluded_cells=excl,
        )

    def rename_table(self, table_id: str, new_name: str) -> None:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute("UPDATE tables SET name=?, updated_utc=? WHERE table_id=?", (new_name, now, table_id))

    def archive_table(self, table_id: str) -> None:
        """Non-destructively hide a table while preserving immutable table_snapshots."""
        now = utc_now_iso()
        with self.conn:
            self.conn.execute("UPDATE tables SET is_archived=1, updated_utc=? WHERE table_id=?", (now, table_id))
            self.conn.execute("DELETE FROM graphs WHERE table_id=?", (table_id,))
            self.conn.execute("DELETE FROM analyses WHERE table_id=?", (table_id,))

    def list_snapshots(self, table_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT snapshot_id, snapshot_label, revision, data_sha256, source_info, created_utc FROM table_snapshots WHERE table_id=? ORDER BY revision ASC",
            (table_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_snapshot_data(self, snapshot_id: str) -> tuple[list[ColumnMeta], list[list[Any]], str]:
        r = self.conn.execute("SELECT * FROM table_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        if not r:
            raise KeyError(f"Snapshot not found: {snapshot_id}")
        cols = [ColumnMeta.from_dict(d) for d in json.loads(r["columns_json"])]
        rows = json.loads(r["rows_json"])
        return cols, rows, r["data_sha256"]

    def attempt_mutate_snapshot(self, snapshot_id: str) -> None:
        """Explicit helper demonstrating/testing DB-level immutability."""
        try:
            self.conn.execute(
                "UPDATE table_snapshots SET snapshot_label='corrupted' WHERE snapshot_id=?",
                (snapshot_id,),
            )
            self.conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ImmutableSnapshotError(str(exc)) from exc

    # ── Analyses & Runs ───────────────────────────────────────────────────
    def save_analysis_spec(self, spec: AnalysisSpec) -> AnalysisSpec:
        aid = spec.analysis_id or _uid("anl")
        now = utc_now_iso()
        role_json = json.dumps(spec.role_mapping, ensure_ascii=False)
        opt_json = json.dumps(spec.options, ensure_ascii=False)
        with self.conn:
            exists = self.conn.execute("SELECT 1 FROM analyses WHERE analysis_id=?", (aid,)).fetchone()
            if exists:
                self.conn.execute(
                    """UPDATE analyses
                       SET name=?, method_id=?, engine_id=?, role_mapping_json=?, options_json=?,
                           is_stale=1, updated_utc=?
                       WHERE analysis_id=?""",
                    (spec.name, spec.method_id, spec.engine_id, role_json, opt_json, now, aid),
                )
            else:
                self.conn.execute(
                    """INSERT INTO analyses
                       (analysis_id, project_id, table_id, name, method_id, engine_id,
                        role_mapping_json, options_json, is_stale, created_utc, updated_utc)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (aid, spec.project_id, spec.table_id, spec.name, spec.method_id, spec.engine_id, role_json, opt_json, 1, now, now),
                )
        spec.analysis_id = aid
        return spec

    def list_analyses(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM analyses WHERE project_id=? ORDER BY created_utc ASC",
            (project_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["role_mapping"] = json.loads(d.pop("role_mapping_json"))
            d["options"] = json.loads(d.pop("options_json"))
            d["is_stale"] = bool(d["is_stale"])
            out.append(d)
        return out

    def rename_analysis(self, analysis_id: str, new_name: str) -> None:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute("UPDATE analyses SET name=?, updated_utc=? WHERE analysis_id=?", (new_name, now, analysis_id))

    def delete_analysis(self, analysis_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM analyses WHERE analysis_id=?", (analysis_id,))

    def get_analysis_spec(self, analysis_id: str) -> tuple[AnalysisSpec, bool, str | None]:
        r = self.conn.execute("SELECT * FROM analyses WHERE analysis_id=?", (analysis_id,)).fetchone()
        if not r:
            raise KeyError(f"Analysis not found: {analysis_id}")
        spec = AnalysisSpec(
            analysis_id=r["analysis_id"],
            project_id=r["project_id"],
            table_id=r["table_id"],
            name=r["name"],
            method_id=r["method_id"],
            engine_id=r["engine_id"],
            role_mapping=json.loads(r["role_mapping_json"]),
            options=json.loads(r["options_json"]),
        )
        return spec, bool(r["is_stale"]), r["latest_run_id"]

    def record_analysis_run(self, result: AnalysisResult, table_sha_at_run: str | None = None) -> None:
        now = utc_now_iso()
        tbl = self.get_table(result.table_id)
        match_sha = table_sha_at_run if table_sha_at_run is not None else result.input_sha256
        is_current = (match_sha == tbl.data_sha256) and (result.status == "ok")
        payload = json.dumps(result.to_dict(), ensure_ascii=False)
        with self.conn:
            self.conn.execute(
                """INSERT INTO analysis_runs
                   (run_id, analysis_id, table_id, table_revision, input_sha256, status,
                    engine_id, engine_version, method_id, error_code, error_message, result_json,
                    generated_script_lang, generated_script, methods_text_ru, methods_text_en,
                    validated_status, duration_ms, created_utc)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    result.run_id,
                    result.analysis_id,
                    result.table_id,
                    result.table_revision,
                    result.input_sha256,
                    result.status,
                    result.engine_id,
                    result.engine_version,
                    result.method_id,
                    result.error_code,
                    result.error_message,
                    payload,
                    result.generated_script_lang,
                    result.generated_script,
                    result.methods_text_ru,
                    result.methods_text_en,
                    result.validated_status,
                    result.duration_ms,
                    now,
                ),
            )
            self.conn.execute(
                "UPDATE analyses SET latest_run_id=?, is_stale=?, updated_utc=? WHERE analysis_id=?",
                (result.run_id, 0 if is_current else 1, now, result.analysis_id),
            )
            if is_current:
                self.conn.execute(
                    "UPDATE graphs SET is_stale=0, updated_utc=? WHERE analysis_id=?",
                    (now, result.analysis_id),
                )

    def get_latest_run(self, analysis_id: str) -> AnalysisResult | None:
        r = self.conn.execute(
            """SELECT ar.*, a.is_stale AS analysis_stale
               FROM analyses a
               LEFT JOIN analysis_runs ar ON ar.run_id = a.latest_run_id
               WHERE a.analysis_id=?""",
            (analysis_id,),
        ).fetchone()
        if not r or r["run_id"] is None:
            return None
        d = json.loads(r["result_json"])
        d["is_stale"] = bool(r["analysis_stale"])
        return AnalysisResult(**d)

    # ── Graphs ────────────────────────────────────────────────────────────
    def save_graph(self, spec: GraphSpec) -> GraphSpec:
        gid = spec.graph_id or _uid("grp")
        now = utc_now_iso()
        opt_json = json.dumps(spec.options, ensure_ascii=False)
        with self.conn:
            exists = self.conn.execute("SELECT 1 FROM graphs WHERE graph_id=?", (gid,)).fetchone()
            if exists:
                self.conn.execute(
                    """UPDATE graphs
                       SET name=?, graph_type=?, analysis_id=?, options_json=?, is_stale=?, updated_utc=?
                       WHERE graph_id=?""",
                    (spec.name, spec.graph_type, spec.analysis_id, opt_json, int(spec.is_stale), now, gid),
                )
            else:
                self.conn.execute(
                    """INSERT INTO graphs
                       (graph_id, project_id, table_id, analysis_id, name, graph_type,
                        options_json, is_stale, created_utc, updated_utc)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (gid, spec.project_id, spec.table_id, spec.analysis_id, spec.name, spec.graph_type, opt_json, int(spec.is_stale), now, now),
                )
        spec.graph_id = gid
        return spec

    def get_graph(self, graph_id: str) -> GraphSpec:
        r = self.conn.execute("SELECT * FROM graphs WHERE graph_id=?", (graph_id,)).fetchone()
        if not r:
            raise KeyError(f"Graph not found: {graph_id}")
        return GraphSpec(
            graph_id=r["graph_id"],
            project_id=r["project_id"],
            table_id=r["table_id"],
            analysis_id=r["analysis_id"],
            name=r["name"],
            graph_type=r["graph_type"],
            options=json.loads(r["options_json"]),
            is_stale=bool(r["is_stale"]),
        )

    def rename_graph(self, graph_id: str, new_name: str) -> None:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute("UPDATE graphs SET name=?, updated_utc=? WHERE graph_id=?", (new_name, now, graph_id))

    def delete_graph(self, graph_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM graphs WHERE graph_id=?", (graph_id,))

    def list_graphs(self, project_id: str) -> list[GraphSpec]:
        rows = self.conn.execute(
            "SELECT * FROM graphs WHERE project_id=? ORDER BY created_utc ASC",
            (project_id,),
        ).fetchall()
        return [
            GraphSpec(
                graph_id=r["graph_id"],
                project_id=r["project_id"],
                table_id=r["table_id"],
                analysis_id=r["analysis_id"],
                name=r["name"],
                graph_type=r["graph_type"],
                options=json.loads(r["options_json"]),
                is_stale=bool(r["is_stale"]),
            )
            for r in rows
        ]

    # ── Strict Publication Export Gate ────────────────────────────────────
    def assert_exportable(self, analysis_id: str) -> AnalysisResult:
        """Forbid publication export of stale or failed analyses."""
        result = self.get_latest_run(analysis_id)
        if result is None:
            raise ExportBlockedError("Analysis has not been executed yet.")
        if result.status != "ok":
            raise ExportBlockedError(
                f"Cannot export failed analysis ({result.error_code}): {result.error_message}"
            )
        if result.is_stale:
            raise ExportBlockedError(
                "Cannot export STALE analysis: underlying table data changed after the last run. Re-run first."
            )
        return result
