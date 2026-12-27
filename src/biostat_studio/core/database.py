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
    AgentPermissions,
    AnalysisResult,
    AnalysisSpec,
    ColumnMeta,
    ExportBlockedError,
    GraphSpec,
    ImmutableSnapshotError,
    LayoutSpec,
    RevisionConflictError,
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
    revision      INTEGER NOT NULL DEFAULT 1,
    is_stale      INTEGER NOT NULL DEFAULT 0,
    created_utc   TEXT NOT NULL,
    updated_utc   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS layouts (
    layout_id       TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    grid_rows       INTEGER NOT NULL DEFAULT 2,
    grid_cols       INTEGER NOT NULL DEFAULT 2,
    panel_ids_json  TEXT NOT NULL DEFAULT '[]',
    options_json    TEXT NOT NULL DEFAULT '{}',
    revision        INTEGER NOT NULL DEFAULT 1,
    is_stale        INTEGER NOT NULL DEFAULT 0,
    created_utc     TEXT NOT NULL,
    updated_utc     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_permissions (
    id                        INTEGER PRIMARY KEY CHECK (id = 1),
    read_datasets             INTEGER NOT NULL DEFAULT 1,
    run_analysis              INTEGER NOT NULL DEFAULT 1,
    edit_graphs               INTEGER NOT NULL DEFAULT 1,
    export_figures            INTEGER NOT NULL DEFAULT 1,
    modify_original_datasets  INTEGER NOT NULL DEFAULT 0,
    updated_utc               TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_audit_log (
    event_id      TEXT PRIMARY KEY,
    timestamp_utc TEXT NOT NULL,
    actor         TEXT NOT NULL,
    client_name   TEXT NOT NULL DEFAULT '',
    tool_name     TEXT NOT NULL,
    project_id    TEXT NOT NULL DEFAULT '',
    target_type   TEXT NOT NULL DEFAULT '',
    target_id     TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL,
    summary       TEXT NOT NULL DEFAULT '',
    params_json   TEXT NOT NULL DEFAULT '{}',
    warnings_json TEXT NOT NULL DEFAULT '[]',
    duration_ms   REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS gui_navigation_requests (
    req_id       TEXT PRIMARY KEY,
    target_type  TEXT NOT NULL,
    target_id    TEXT NOT NULL DEFAULT '',
    requested_by TEXT NOT NULL DEFAULT 'mcp',
    consumed     INTEGER NOT NULL DEFAULT 0,
    created_utc  TEXT NOT NULL
);
"""


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class BioStatDatabase:
    """Thread-safe-per-call SQLite repository for BioStat Studio projects."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000;")
        self.conn.executescript(SCHEMA_SQL)
        # Non-destructive schema migrations (v0.3 excluded_json, v0.4 is_archived, v0.6 graphs.revision)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(tables)").fetchall()}
        if "excluded_json" not in cols:
            self.conn.execute("ALTER TABLE tables ADD COLUMN excluded_json TEXT NOT NULL DEFAULT '[]'")
        if "is_archived" not in cols:
            self.conn.execute("ALTER TABLE tables ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0")
        gcols = {r["name"] for r in self.conn.execute("PRAGMA table_info(graphs)").fetchall()}
        if "revision" not in gcols:
            self.conn.execute("ALTER TABLE graphs ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
        # Seed default agent permissions row (modify_original_datasets strictly OFF by default)
        self.conn.execute(
            """INSERT OR IGNORE INTO agent_permissions
               (id, read_datasets, run_analysis, edit_graphs, export_figures, modify_original_datasets, updated_utc)
               VALUES (1, 1, 1, 1, 1, 0, ?)""",
            (utc_now_iso(),),
        )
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
        expected_revision: int | None = None,
    ) -> TableData:
        """Save a new table revision and mark ALL dependent analyses, graphs & layouts stale."""
        existing = self.get_table(table_id)
        if expected_revision is not None and int(expected_revision) != existing.revision:
            raise RevisionConflictError(
                f"Table '{table_id}' revision conflict: expected rev {expected_revision}, stored rev {existing.revision}."
            )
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
            # Propagate stale flag to all downstream analyses, graphs & referencing layouts
            self.conn.execute(
                "UPDATE analyses SET is_stale=1, updated_utc=? WHERE table_id=?",
                (now, table_id),
            )
            affected_gids = [
                r["graph_id"]
                for r in self.conn.execute("SELECT graph_id FROM graphs WHERE table_id=?", (table_id,)).fetchall()
            ]
            self.conn.execute(
                "UPDATE graphs SET is_stale=1, updated_utc=? WHERE table_id=?",
                (now, table_id),
            )
            ref_tokens = {table_id} | {f"graph:{gid}" for gid in affected_gids}
            for lr in self.conn.execute(
                "SELECT layout_id, panel_ids_json FROM layouts WHERE project_id=?",
                (existing.project_id,),
            ).fetchall():
                pids = json.loads(lr["panel_ids_json"] or "[]")
                if any(str(pid) in ref_tokens for pid in pids):
                    self.conn.execute(
                        "UPDATE layouts SET is_stale=1, updated_utc=? WHERE layout_id=?",
                        (now, lr["layout_id"]),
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
    def save_graph(self, spec: GraphSpec, expected_revision: int | None = None) -> GraphSpec:
        gid = spec.graph_id or _uid("grp")
        now = utc_now_iso()
        opt_json = json.dumps(spec.options, ensure_ascii=False)
        with self.conn:
            exists = self.conn.execute(
                "SELECT revision FROM graphs WHERE graph_id=?", (gid,)
            ).fetchone()
            if exists:
                cur_rev = int(exists["revision"])
                if expected_revision is not None and int(expected_revision) != cur_rev:
                    raise RevisionConflictError(
                        f"Graph '{gid}' revision conflict: expected rev {expected_revision}, stored rev {cur_rev}."
                    )
                new_rev = cur_rev + 1
                self.conn.execute(
                    """UPDATE graphs
                       SET name=?, graph_type=?, analysis_id=?, options_json=?, revision=?, is_stale=?, updated_utc=?
                       WHERE graph_id=?""",
                    (spec.name, spec.graph_type, spec.analysis_id, opt_json, new_rev, int(spec.is_stale), now, gid),
                )
            else:
                new_rev = 1
                self.conn.execute(
                    """INSERT INTO graphs
                       (graph_id, project_id, table_id, analysis_id, name, graph_type,
                        options_json, revision, is_stale, created_utc, updated_utc)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (gid, spec.project_id, spec.table_id, spec.analysis_id, spec.name, spec.graph_type, opt_json, new_rev, int(spec.is_stale), now, now),
                )
        spec.graph_id = gid
        spec.revision = new_rev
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
            revision=int(r["revision"]) if "revision" in r.keys() else 1,
        )

    def rename_graph(self, graph_id: str, new_name: str) -> None:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute(
                "UPDATE graphs SET name=?, revision=revision+1, updated_utc=? WHERE graph_id=?",
                (new_name, now, graph_id),
            )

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
                revision=int(r["revision"]) if "revision" in r.keys() else 1,
            )
            for r in rows
        ]

    # ── Layouts (Multi-panel Figures) ─────────────────────────────────────
    def save_layout(self, spec: LayoutSpec, expected_revision: int | None = None) -> LayoutSpec:
        lid = spec.layout_id or _uid("lay")
        now = utc_now_iso()
        pids_json = json.dumps([str(p or "") for p in spec.panel_ids], ensure_ascii=False)
        opt_json = json.dumps(spec.options or {}, ensure_ascii=False)
        nrows, ncols = int(spec.grid[0]), int(spec.grid[1])
        with self.conn:
            exists = self.conn.execute(
                "SELECT revision FROM layouts WHERE layout_id=?", (lid,)
            ).fetchone()
            if exists:
                cur_rev = int(exists["revision"])
                if expected_revision is not None and int(expected_revision) != cur_rev:
                    raise RevisionConflictError(
                        f"Layout '{lid}' revision conflict: expected rev {expected_revision}, stored rev {cur_rev}."
                    )
                new_rev = cur_rev + 1
                self.conn.execute(
                    """UPDATE layouts
                       SET name=?, grid_rows=?, grid_cols=?, panel_ids_json=?, options_json=?,
                           revision=?, is_stale=?, updated_utc=?
                       WHERE layout_id=?""",
                    (spec.name, nrows, ncols, pids_json, opt_json, new_rev, int(spec.is_stale), now, lid),
                )
            else:
                new_rev = 1
                self.conn.execute(
                    """INSERT INTO layouts
                       (layout_id, project_id, name, grid_rows, grid_cols, panel_ids_json,
                        options_json, revision, is_stale, created_utc, updated_utc)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (lid, spec.project_id, spec.name, nrows, ncols, pids_json, opt_json, new_rev, int(spec.is_stale), now, now),
                )
        spec.layout_id = lid
        spec.revision = new_rev
        return spec

    def get_layout(self, layout_id: str) -> LayoutSpec:
        r = self.conn.execute("SELECT * FROM layouts WHERE layout_id=?", (layout_id,)).fetchone()
        if not r:
            raise KeyError(f"Layout not found: {layout_id}")
        return LayoutSpec(
            layout_id=r["layout_id"],
            project_id=r["project_id"],
            name=r["name"],
            grid=(int(r["grid_rows"]), int(r["grid_cols"])),
            panel_ids=json.loads(r["panel_ids_json"] or "[]"),
            options=json.loads(r["options_json"] or "{}"),
            revision=int(r["revision"]),
            is_stale=bool(r["is_stale"]),
        )

    def list_layouts(self, project_id: str) -> list[LayoutSpec]:
        rows = self.conn.execute(
            "SELECT * FROM layouts WHERE project_id=? ORDER BY created_utc ASC",
            (project_id,),
        ).fetchall()
        return [
            LayoutSpec(
                layout_id=r["layout_id"],
                project_id=r["project_id"],
                name=r["name"],
                grid=(int(r["grid_rows"]), int(r["grid_cols"])),
                panel_ids=json.loads(r["panel_ids_json"] or "[]"),
                options=json.loads(r["options_json"] or "{}"),
                revision=int(r["revision"]),
                is_stale=bool(r["is_stale"]),
            )
            for r in rows
        ]

    def rename_layout(self, layout_id: str, new_name: str) -> None:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute(
                "UPDATE layouts SET name=?, revision=revision+1, updated_utc=? WHERE layout_id=?",
                (new_name, now, layout_id),
            )

    def delete_layout(self, layout_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM layouts WHERE layout_id=?", (layout_id,))

    # ── Agent Permissions & Audit Log ─────────────────────────────────────
    def get_agent_permissions(self) -> AgentPermissions:
        r = self.conn.execute("SELECT * FROM agent_permissions WHERE id=1").fetchone()
        if not r:
            return AgentPermissions()
        return AgentPermissions(
            read_datasets=bool(r["read_datasets"]),
            run_analysis=bool(r["run_analysis"]),
            edit_graphs=bool(r["edit_graphs"]),
            export_figures=bool(r["export_figures"]),
            modify_original_datasets=bool(r["modify_original_datasets"]),
        )

    def set_agent_permissions(self, perms: AgentPermissions) -> AgentPermissions:
        now = utc_now_iso()
        with self.conn:
            self.conn.execute(
                """INSERT INTO agent_permissions
                   (id, read_datasets, run_analysis, edit_graphs, export_figures, modify_original_datasets, updated_utc)
                   VALUES (1, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     read_datasets=excluded.read_datasets,
                     run_analysis=excluded.run_analysis,
                     edit_graphs=excluded.edit_graphs,
                     export_figures=excluded.export_figures,
                     modify_original_datasets=excluded.modify_original_datasets,
                     updated_utc=excluded.updated_utc""",
                (
                    int(bool(perms.read_datasets)),
                    int(bool(perms.run_analysis)),
                    int(bool(perms.edit_graphs)),
                    int(bool(perms.export_figures)),
                    int(bool(perms.modify_original_datasets)),
                    now,
                ),
            )
        return self.get_agent_permissions()

    def record_audit_log(
        self,
        actor: str,
        tool_name: str,
        status: str,
        *,
        client_name: str = "",
        project_id: str = "",
        target_type: str = "",
        target_id: str = "",
        summary: str = "",
        params: dict[str, Any] | None = None,
        warnings: list[Any] | None = None,
        duration_ms: float = 0.0,
    ) -> str:
        eid = _uid("aud")
        now = utc_now_iso()
        params_json = json.dumps(params or {}, ensure_ascii=False, default=str)
        warnings_json = json.dumps(warnings or [], ensure_ascii=False, default=str)
        with self.conn:
            self.conn.execute(
                """INSERT INTO agent_audit_log
                   (event_id, timestamp_utc, actor, client_name, tool_name, project_id,
                    target_type, target_id, status, summary, params_json, warnings_json, duration_ms)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    eid,
                    now,
                    actor,
                    client_name,
                    tool_name,
                    project_id,
                    target_type,
                    target_id,
                    status,
                    summary,
                    params_json,
                    warnings_json,
                    float(duration_ms),
                ),
            )
        return eid

    def list_audit_logs(
        self,
        limit: int = 200,
        actor_filter: str = "",
        status_filter: str = "",
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if actor_filter and actor_filter != "all":
            clauses.append("actor=?")
            args.append(actor_filter)
        if status_filter and status_filter != "all":
            clauses.append("status=?")
            args.append(status_filter)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        args.append(max(1, min(int(limit), 2000)))
        rows = self.conn.execute(
            f"SELECT * FROM agent_audit_log {where} ORDER BY rowid DESC LIMIT ?",
            tuple(args),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["params"] = json.loads(d.pop("params_json") or "{}")
            d["warnings"] = json.loads(d.pop("warnings_json") or "[]")
            out.append(d)
        return out

    # ── GUI Navigation Queue & Sync Fingerprint ───────────────────────────
    def enqueue_gui_navigation(
        self,
        target_type: str,
        target_id: str = "",
        requested_by: str = "mcp",
    ) -> str:
        rid = _uid("nav")
        with self.conn:
            self.conn.execute(
                """INSERT INTO gui_navigation_requests
                   (req_id, target_type, target_id, requested_by, consumed, created_utc)
                   VALUES (?,?,?,?,0,?)""",
                (rid, target_type, target_id, requested_by, utc_now_iso()),
            )
        return rid

    def pop_gui_navigation_requests(self) -> list[dict[str, Any]]:
        with self.conn:
            rows = self.conn.execute(
                "SELECT * FROM gui_navigation_requests WHERE consumed=0 ORDER BY rowid ASC"
            ).fetchall()
            if rows:
                ids = [r["req_id"] for r in rows]
                placeholders = ",".join("?" for _ in ids)
                self.conn.execute(
                    f"UPDATE gui_navigation_requests SET consumed=1 WHERE req_id IN ({placeholders})",
                    tuple(ids),
                )
        return [dict(r) for r in rows]

    def get_workspace_fingerprint(self, project_id: str) -> str:
        parts: list[Any] = []
        for sql in (
            "SELECT COUNT(*), COALESCE(MAX(revision),0), COALESCE(MAX(updated_utc),''), COALESCE(SUM(is_archived),0) FROM tables WHERE project_id=?",
            "SELECT COUNT(*), COALESCE(SUM(is_stale),0), COALESCE(MAX(updated_utc),'') FROM analyses WHERE project_id=?",
            "SELECT COUNT(*), COALESCE(MAX(revision),0), COALESCE(SUM(is_stale),0), COALESCE(MAX(updated_utc),'') FROM graphs WHERE project_id=?",
            "SELECT COUNT(*), COALESCE(MAX(revision),0), COALESCE(SUM(is_stale),0), COALESCE(MAX(updated_utc),'') FROM layouts WHERE project_id=?",
        ):
            parts.append(tuple(self.conn.execute(sql, (project_id,)).fetchone()))
        parts.append(tuple(self.conn.execute(
            "SELECT read_datasets, run_analysis, edit_graphs, export_figures, modify_original_datasets, updated_utc FROM agent_permissions WHERE id=1"
        ).fetchone() or ()))
        parts.append(tuple(self.conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(rowid),0) FROM agent_audit_log"
        ).fetchone()))
        return repr(parts)

    def count_distinct_hypothesis_methods_on_revision(self, table_id: str, table_revision: int) -> list[str]:
        rows = self.conn.execute(
            """SELECT DISTINCT method_id FROM analysis_runs
               WHERE table_id=? AND table_revision=? AND status='ok'
               ORDER BY method_id ASC""",
            (table_id, int(table_revision)),
        ).fetchall()
        return [str(r["method_id"]) for r in rows]

    def list_analysis_runs(self, analysis_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT run_id, table_id, table_revision, input_sha256, status, engine_id,
                      engine_version, method_id, error_code, error_message, validated_status,
                      duration_ms, created_utc
               FROM analysis_runs WHERE analysis_id=? ORDER BY rowid DESC LIMIT ?""",
            (analysis_id, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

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
