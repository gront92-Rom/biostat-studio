"""Main BioStat Studio desktop window (PySide6) — Spreadsheet-first Prism workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QStatusBar,
    QTabWidget,
    QToolBar,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from biostat_studio.core.config import DEFAULT_DATA_DIR, detect_runtime
from biostat_studio.core.database import BioStatDatabase
from biostat_studio.core.dual_view import detect_pseudoreplication, spreadsheet_to_structured
from biostat_studio.core.io_tabular import (
    export_tabular_file,
    import_tabular_file,
    transpose_matrix,
)
from biostat_studio.core.models import (
    AnalysisSpec,
    ExportBlockedError,
    GraphSpec,
    TableData,
    TableType,
)
from biostat_studio.core.prism_pzfx import import_prism_pzfx
from biostat_studio.core.provenance import canonical_table_sha256, export_standalone_zip_bundle
from biostat_studio.core.registry import get_engine
from biostat_studio.ui.analyze_dialog import AnalyzeDialog
from biostat_studio.ui.graph_view import GraphView
from biostat_studio.ui.layout_view import LayoutView
from biostat_studio.ui.new_table_dialog import NewTableDialog
from biostat_studio.ui.results_view import ResultsView
from biostat_studio.ui.table_model import BioStatTableModel
from biostat_studio.ui.table_view import BioStatTableView
from biostat_studio.ui.theme import APP_QSS
from biostat_studio.validation.reference_cases import all_demo_tables
from biostat_studio.workers.python_runner import run_python_analysis
from biostat_studio.workers.r_runner import run_r_analysis


class MainWindow(QMainWindow):
    def __init__(self, db_path: str | Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle("BioStat Studio v0.3 — Offline Biostatistics Workbench")
        self.resize(1320, 820)
        self.setStyleSheet(APP_QSS)

        self.runtime = detect_runtime()
        target_db = Path(db_path) if db_path else (DEFAULT_DATA_DIR / "biostat_workspace.sqlite")
        self.db = BioStatDatabase(target_db)
        self.project_id = self._ensure_project()
        self._active_table: TableData | None = None
        self._active_analysis_id: str | None = None
        self._suppress_save = False

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(180)
        self._save_timer.timeout.connect(self._flush_active_table)

        self._build_toolbar()
        self._build_layout()
        self._refresh_tree()

        # Select first table automatically
        tables = self.db.list_tables(self.project_id)
        if tables:
            self._load_table(tables[0]["table_id"])

    def _ensure_project(self) -> str:
        projects = self.db.list_projects()
        if projects:
            return projects[0]["project_id"]
        pid = self.db.create_project("BioStat Demo Workspace", "Seeded synthetic demonstration tables.")
        for name, ttype, cols, rows, notes in all_demo_tables():
            self.db.create_table(pid, name, ttype, cols, rows, notes=notes, source_info="demo_seed")
        return pid

    # ── UI Construction ───────────────────────────────────────────────────
    def _build_toolbar(self) -> None:
        tb = QToolBar("Main toolbar")
        tb.setMovable(False)
        self.addToolBar(tb)

        def add_btn(label: str, slot: Any, object_name: str = "") -> QToolButton:
            btn = QToolButton()
            btn.setText(label)
            if object_name:
                btn.setObjectName(object_name)
            btn.clicked.connect(slot)
            tb.addWidget(btn)
            return btn

        add_btn("Import", self._import_file)
        add_btn("New table", self._new_table)
        add_btn("Transpose", self._transpose_active)
        tb.addSeparator()
        add_btn("Analyze", self._open_analyze_dialog, "primaryBtn")
        add_btn("Re-run stale", self._rerun_all_stale)
        add_btn("Create graph", self._create_graph_from_active)
        add_btn("Export table", self._export_table)
        tb.addSeparator()
        add_btn("Undo", self._undo)
        add_btn("Redo", self._redo)
        tb.addSeparator()
        tb.addWidget(QLabel("Dec:"))
        self.decimal_combo = QComboBox()
        self.decimal_combo.addItem(".", ".")
        self.decimal_combo.addItem(",", ",")
        self.decimal_combo.setToolTip("Decimal separator used for Excel paste and CSV/TSV import")
        self.decimal_combo.currentIndexChanged.connect(self._on_decimal_changed)
        tb.addWidget(self.decimal_combo)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)

        r_status = "R ready" if self.runtime.rscript_exe else "R missing"
        r_color = "#1f7a68" if self.runtime.rscript_exe else "#9a6012"
        self.runtime_pill = QLabel(f"Py {self.runtime.python_version}  ·  {r_status}  ·  Offline")
        self.runtime_pill.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.runtime_pill.setStyleSheet(
            f"background: #f8fafc; border: 1px solid #d8dee6; color: {r_color}; "
            f"border-radius: 10px; padding: 4px 10px; font-size: 12px; font-weight: 600;"
        )
        tb.addWidget(self.runtime_pill)

    def _build_layout(self) -> None:
        splitter = QSplitter(Qt.Horizontal)

        # Left project navigator
        left = QWidget()
        llay = QVBoxLayout(left)
        llay.setContentsMargins(8, 8, 4, 8)
        hdr = QLabel("PROJECT")
        hdr.setStyleSheet("color: #64748b; font-size: 11px; font-weight: 700; letter-spacing: 0.8px; padding-left: 4px;")
        llay.addWidget(hdr)
        self.project_tree = QTreeWidget()
        self.project_tree.setHeaderHidden(True)
        self.project_tree.itemClicked.connect(self._on_tree_click)
        llay.addWidget(self.project_tree, 1)
        left.setMinimumWidth(235)
        left.setMaximumWidth(340)
        splitter.addWidget(left)

        # Center workspace tabs
        center = QWidget()
        clay = QVBoxLayout(center)
        clay.setContentsMargins(4, 8, 8, 8)

        self.table_banner = QLabel("Data Table")
        self.table_banner.setStyleSheet("font-size: 16px; font-weight: 600; color: #16202a; padding: 0 2px 2px 2px;")
        clay.addWidget(self.table_banner)

        self.pseudo_banner = QLabel("")
        self.pseudo_banner.setWordWrap(True)
        self.pseudo_banner.setVisible(False)
        clay.addWidget(self.pseudo_banner)

        self.workspace_tabs = QTabWidget()

        # Spreadsheet view (primary!)
        self.sheet_model = BioStatTableModel(editable=True, parent=self)
        self.sheet_model.tableMutated.connect(self._on_sheet_mutated)
        self.sheet_view = BioStatTableView(editable=True)
        self.sheet_view.setModel(self.sheet_model)
        self.sheet_view.analyzeSelectionRequested.connect(self._open_analyze_selection)
        self.sheet_view.statusHint.connect(lambda msg: self.status_bar.showMessage(msg, 7000))
        self.workspace_tabs.addTab(self.sheet_view, "Spreadsheet view")

        # Synchronized Structured (long) view
        self.struct_model = BioStatTableModel(editable=False, parent=self)
        self.struct_view = BioStatTableView(editable=False)
        self.struct_view.setModel(self.struct_model)
        self.workspace_tabs.addTab(self.struct_view, "Structured data view")

        # Results view
        self.results_view = ResultsView()
        self.results_view.rerunRequested.connect(self._rerun_analysis)
        self.results_view.exportBundleRequested.connect(self._export_analysis_bundle)
        self.workspace_tabs.addTab(self.results_view, "Results")

        # Graph view
        self.graph_view = GraphView()
        self.workspace_tabs.addTab(self.graph_view, "Graph")

        # Multi-panel Figure Layout (A–D)
        self.layout_view = LayoutView()
        self.workspace_tabs.addTab(self.layout_view, "Layout (A–D)")

        clay.addWidget(self.workspace_tabs, 1)
        splitter.addWidget(center)
        splitter.setSizes([255, 1050])
        self.setCentralWidget(splitter)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

    # ── Tree management ───────────────────────────────────────────────────
    def _refresh_tree(self) -> None:
        self.project_tree.clear()
        grp_tbl = QTreeWidgetItem(["Data tables"])
        grp_anl = QTreeWidgetItem(["Analyses"])
        grp_grp = QTreeWidgetItem(["Graphs"])
        for g in (grp_tbl, grp_anl, grp_grp):
            f = g.font(0)
            f.setBold(True)
            g.setFont(0, f)
            g.setFlags(Qt.ItemIsEnabled)
            self.project_tree.addTopLevelItem(g)

        for t in self.db.list_tables(self.project_id):
            it = QTreeWidgetItem([t["name"]])
            it.setData(0, Qt.UserRole, ("table", t["table_id"]))
            it.setToolTip(0, f"{t['table_type']} · rev {t['revision']} · SHA {t['data_sha256'][:10]}")
            grp_tbl.addChild(it)

        for a in self.db.list_analyses(self.project_id):
            latest = self.db.get_latest_run(a["analysis_id"])
            if latest and latest.status != "ok":
                suffix = "  [ERR]"
            elif a["is_stale"]:
                suffix = "  [STALE]"
            else:
                suffix = "  [OK]"
            it = QTreeWidgetItem([f"{a['name']}{suffix}"])
            it.setData(0, Qt.UserRole, ("analysis", a["analysis_id"]))
            grp_anl.addChild(it)

        for gp in self.db.list_graphs(self.project_id):
            suffix = "  [STALE]" if gp.is_stale else ""
            it = QTreeWidgetItem([f"{gp.name}{suffix}"])
            it.setData(0, Qt.UserRole, ("graph", gp.graph_id))
            grp_grp.addChild(it)

        for g in (grp_tbl, grp_anl, grp_grp):
            g.setExpanded(True)
        self._refresh_layout_sources()

    def _refresh_layout_sources(self) -> None:
        sources: list[dict[str, Any]] = []
        analyses_by_tbl: dict[str, list[dict[str, Any]]] = {}
        for a in self.db.list_analyses(self.project_id):
            analyses_by_tbl.setdefault(a["table_id"], []).append(a)
        for t in self.db.list_tables(self.project_id):
            tbl = self.db.get_table(t["table_id"])
            scols, srows = spreadsheet_to_structured(tbl)
            rep = detect_pseudoreplication(scols, srows)
            anls = analyses_by_tbl.get(t["table_id"], [])
            is_stale = any(a["is_stale"] for a in anls)
            has_err = any((self.db.get_latest_run(a["analysis_id"]) or type("X", (), {"status": "ok"})()).status != "ok" for a in anls)
            sources.append({
                "id": t["table_id"],
                "title": tbl.name,
                "cols": scols,
                "rows": srows,
                "ptype": "superplot" if rep.is_detected else "grouped_scatter",
                "is_stale": is_stale,
                "has_error": has_err,
            })
        self.layout_view.set_sources(sources)

    def _on_decimal_changed(self) -> None:
        dec = self.decimal_combo.currentData() or "."
        self.sheet_view.decimal_separator = dec
        self.status_bar.showMessage(f"Decimal separator set to '{dec}' for Excel paste & CSV/TSV import.", 4000)

    def _on_tree_click(self, item: QTreeWidgetItem, _col: int) -> None:
        payload = item.data(0, Qt.UserRole)
        if not payload:
            return
        kind, obj_id = payload
        if kind == "table":
            self._flush_active_table()
            self._load_table(obj_id)
            self.workspace_tabs.setCurrentIndex(0)
        elif kind == "analysis":
            self._flush_active_table()
            self._open_analysis(obj_id)
        elif kind == "graph":
            self._flush_active_table()
            self._open_graph(obj_id)

    # ── Table lifecycle ───────────────────────────────────────────────────
    def _load_table(self, table_id: str) -> None:
        tbl = self.db.get_table(table_id)
        self._active_table = tbl
        self._suppress_save = True
        try:
            self.sheet_model.load_table(tbl.columns, tbl.rows, clear_undo=True, excluded_cells=tbl.excluded_cells)
            self._refresh_structured_and_audit(tbl)
        finally:
            self._suppress_save = False
        self.sheet_view.horizontalHeader().updateGeometry()
        self.sheet_view.horizontalHeader().viewport().update()
        self._update_header_status(tbl)

    def _refresh_structured_and_audit(self, tbl: TableData) -> None:
        scols, srows = spreadsheet_to_structured(tbl, drop_missing_values=False)
        self.struct_model.load_table(scols, srows, clear_undo=True)
        rep = detect_pseudoreplication(scols, srows)
        if rep.is_detected:
            self.pseudo_banner.setVisible(True)
            self.pseudo_banner.setStyleSheet(
                "background: #fff7e6; border: 1px solid #e0be78; color: #7a4b0b; border-radius: 6px; padding: 5px 10px; font-size: 12px;"
            )
            self.pseudo_banner.setText(rep.message)
        else:
            self.pseudo_banner.setVisible(False)
        linked_res = self.db.get_latest_run(self._active_analysis_id) if self._active_analysis_id else None
        has_stale_anl = any(a["is_stale"] for a in self.db.list_analyses(self.project_id) if a["table_id"] == tbl.table_id)
        has_err_anl = bool(linked_res and linked_res.table_id == tbl.table_id and linked_res.status != "ok")
        self.graph_view.set_data(
            tbl.name,
            scols,
            srows,
            is_stale=has_stale_anl,
            has_error=has_err_anl,
            preferred_type="superplot" if rep.is_detected else None,
            linked_result=linked_res if (linked_res and linked_res.table_id == tbl.table_id) else None,
        )

    def _update_header_status(self, tbl: TableData) -> None:
        self.table_banner.setText(f"{tbl.name}  ·  {tbl.table_type.value}")
        self.status_bar.showMessage(
            f"Rows: {tbl.row_count}  |  Cols: {tbl.col_count}  |  Rev: {tbl.revision}  |  "
            f"SHA-256: {tbl.data_sha256[:12]}  |  Blank ≠ 0 enforced  |  Raw snapshot locked in SQLite"
        )

    def _on_sheet_mutated(self, _reason: str) -> None:
        if self._suppress_save or self._active_table is None:
            return
        self._save_timer.start()

    def _flush_active_table(self) -> None:
        if self._active_table is None:
            return
        if self._save_timer.isActive():
            self._save_timer.stop()
        cols = self.sheet_model.get_columns()
        rows = self.sheet_model.get_rows()
        excl = self.sheet_model.get_excluded_cells()
        updated = self.db.update_table_data(
            self._active_table.table_id, cols, rows, reason="spreadsheet_edit", excluded_cells=excl
        )
        if updated.revision != self._active_table.revision:
            self._active_table = updated
            self._refresh_structured_and_audit(updated)
            self._update_header_status(updated)
            self._refresh_tree()
            if self._active_analysis_id:
                latest = self.db.get_latest_run(self._active_analysis_id)
                self.results_view.show_result(latest)

    # ── Actions ───────────────────────────────────────────────────────────
    def _new_table(self) -> None:
        self._flush_active_table()
        dlg = NewTableDialog(self)
        if dlg.exec():
            name, ttype, cols, rows = dlg.selected()
            tbl = self.db.create_table(self.project_id, name, ttype, cols, rows, source_info="new_table_dialog")
            self._refresh_tree()
            self._load_table(tbl.table_id)
            self.workspace_tabs.setCurrentIndex(0)

    def _import_file(self) -> None:
        self._flush_active_table()
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Import CSV / TSV / XLSX / Prism PZFX",
            "",
            "Supported data (*.csv *.tsv *.xlsx *.xlsm *.txt *.pzfx);;Prism XML (*.pzfx);;All files (*.*)",
        )
        if not path:
            return
        p = Path(path)
        if p.suffix.lower() == ".pzfx":
            try:
                parsed_tables = import_prism_pzfx(p)
            except Exception as exc:
                QMessageBox.critical(self, "Prism PZFX import error", str(exc))
                return
            if not parsed_tables:
                QMessageBox.warning(self, "No tables found", "Selected .pzfx file contains no readable tables.")
                return
            last_id = None
            for pt in parsed_tables:
                tbl = self.db.create_table(
                    self.project_id,
                    pt.title,
                    pt.table_type,
                    pt.columns,
                    pt.rows,
                    notes=pt.note,
                    source_info=f"pzfx:{p.name}",
                    excluded_cells=pt.excluded_cells,
                )
                last_id = tbl.table_id
            self._refresh_tree()
            if last_id:
                self._load_table(last_id)
            self.workspace_tabs.setCurrentIndex(0)
            self.status_bar.showMessage(f"Imported {len(parsed_tables)} table(s) from {p.name} (read-only).", 6000)
            return

        dec = self.decimal_combo.currentData() or "."
        try:
            cols, rows = import_tabular_file(p, has_header=True, decimal_separator=dec)
        except Exception as exc:
            QMessageBox.critical(self, "Import error", str(exc))
            return
        if not cols:
            QMessageBox.warning(self, "Empty file", "Selected file contains no columns.")
            return
        tbl = self.db.create_table(
            self.project_id,
            p.stem,
            TableType.COLUMN,
            cols,
            rows,
            source_info=f"import:{p.name}",
        )
        self._refresh_tree()
        self._load_table(tbl.table_id)
        self.workspace_tabs.setCurrentIndex(0)

    def _export_table(self) -> None:
        self._flush_active_table()
        if not self._active_table:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Export table",
            f"{self._active_table.name}.csv",
            "CSV (*.csv);;TSV (*.tsv);;Excel (*.xlsx)",
        )
        if not path:
            return
        export_tabular_file(path, self._active_table.columns, self._active_table.rows)
        self.status_bar.showMessage(f"Exported table to {path}", 5000)

    def _transpose_active(self) -> None:
        if not self._active_table:
            return
        new_cols, new_rows = transpose_matrix(self.sheet_model.get_columns(), self.sheet_model.get_rows())
        self.sheet_model.replace_all(new_cols, new_rows, "Transpose table", new_excluded=set())
        self._flush_active_table()

    def _undo(self) -> None:
        self.sheet_model.undo_stack.undo()

    def _redo(self) -> None:
        self.sheet_model.undo_stack.redo()

    def _open_analyze_selection(self, min_r: int, max_r: int, min_c: int, max_c: int) -> None:
        self._flush_active_table()
        if not self._active_table:
            return
        sub_cols, sub_rows, auto_ids = self.sheet_model.slice_to_subtable(min_r, max_r, min_c, max_c, auto_attach_ids=True)
        sub_tbl = TableData(
            table_id=self._active_table.table_id,
            project_id=self.project_id,
            name=f"{self._active_table.name} [R{min_r+1}:R{max_r+1}, C{min_c+1}:C{max_c+1}]",
            table_type=self._active_table.table_type,
            columns=sub_cols,
            rows=sub_rows,
        )
        scols, srows = spreadsheet_to_structured(sub_tbl, drop_missing_values=False)
        attach_note = f" + IDs({', '.join(auto_ids)})" if auto_ids else ""
        dlg = AnalyzeDialog(
            project_id=self.project_id,
            table_id=self._active_table.table_id,
            table_name=self._active_table.name,
            structured_cols=scols,
            structured_rows=srows,
            runtime=self.runtime,
            scope_label=f"Selection R{min_r+1}:R{max_r+1}, C{min_c+1}:C{max_c+1}{attach_note}",
            selection_bounds=(min_r, max_r, min_c, max_c),
            parent=self,
        )
        if dlg.exec():
            spec = dlg.get_spec()
            if spec is not None:
                if auto_ids:
                    spec.options["auto_attached_id_cols"] = auto_ids
                saved = self.db.save_analysis_spec(spec)
                self._execute_and_show(saved)

    def _open_analyze_dialog(self) -> None:
        self._flush_active_table()
        if not self._active_table:
            return
        scols, srows = spreadsheet_to_structured(self._active_table, drop_missing_values=False)
        dlg = AnalyzeDialog(
            project_id=self.project_id,
            table_id=self._active_table.table_id,
            table_name=self._active_table.name,
            structured_cols=scols,
            structured_rows=srows,
            runtime=self.runtime,
            parent=self,
        )
        if dlg.exec():
            spec = dlg.get_spec()
            if spec is not None:
                saved = self.db.save_analysis_spec(spec)
                self._execute_and_show(saved)

    def _execute_and_show(self, spec: AnalysisSpec) -> None:
        tbl = self.db.get_table(spec.table_id)
        excl_set = {(int(r), int(c)) for r, c in tbl.excluded_cells}
        bounds = (spec.options or {}).get("selection_bounds")
        auto_attached: list[str] = []
        if bounds and len(bounds) == 4:
            r0, r1, c0, c1 = [int(x) for x in bounds]
            hi_c = min(c1 + 1, len(tbl.columns))
            selected_idx = list(range(c0, hi_c))
            id_roles = ("subject", "subunit", "offset", "label")
            prefix_idx = [i for i, col in enumerate(tbl.columns) if i not in selected_idx and col.role.value in id_roles]
            auto_attached = [tbl.columns[i].name for i in prefix_idx]
            keep_idx = prefix_idx + selected_idx
            sub_cols = [tbl.columns[i] for i in keep_idx]
            sub_rows = [
                [None if (r, i) in excl_set else tbl.rows[r][i] for i in keep_idx]
                for r in range(r0, min(r1 + 1, len(tbl.rows)))
            ]
            run_tbl = TableData(tbl.table_id, tbl.project_id, tbl.name, tbl.table_type, sub_cols, sub_rows)
            input_sha = canonical_table_sha256(sub_cols, sub_rows)
        else:
            masked_rows = [
                [None if (r, c) in excl_set else val for c, val in enumerate(row)]
                for r, row in enumerate(tbl.rows)
            ]
            run_tbl = TableData(tbl.table_id, tbl.project_id, tbl.name, tbl.table_type, tbl.columns, masked_rows)
            input_sha = canonical_table_sha256(tbl.columns, masked_rows) if excl_set else tbl.data_sha256
        scols, srows = spreadsheet_to_structured(run_tbl, drop_missing_values=False)
        eng = get_engine(spec.method_id, spec.engine_id)
        if eng.runtime == "python":
            res = run_python_analysis(spec, scols, srows, tbl.revision, input_sha)
        else:
            res = run_r_analysis(spec, scols, srows, tbl.revision, input_sha, self.runtime.rscript_exe)
        if excl_set:
            res.warnings.insert(0, {
                "code": "PRISM_EXCLUDED_MASKED",
                "severity": "warning",
                "message": f"{len(excl_set)} cell(s) flagged excluded were masked from analysis while retained verbatim in raw storage.",
            })
        if bounds:
            res.provenance["selection_bounds"] = list(bounds)
            res.provenance["slice_sha256"] = input_sha
            if auto_attached:
                res.provenance["auto_attached_id_cols"] = auto_attached
        self.db.record_analysis_run(res, table_sha_at_run=tbl.data_sha256)
        self._active_analysis_id = spec.analysis_id
        self._refresh_tree()
        self.results_view.show_result(res)
        self.workspace_tabs.setCurrentIndex(2)

    def _open_analysis(self, analysis_id: str) -> None:
        self._active_analysis_id = analysis_id
        res = self.db.get_latest_run(analysis_id)
        self.results_view.show_result(res)
        self.workspace_tabs.setCurrentIndex(2)

    def _rerun_analysis(self, analysis_id: str) -> None:
        self._flush_active_table()
        spec, _is_stale, _rid = self.db.get_analysis_spec(analysis_id)
        self._execute_and_show(spec)

    def _rerun_all_stale(self) -> None:
        self._flush_active_table()
        stale = [a for a in self.db.list_analyses(self.project_id) if a["is_stale"]]
        if not stale:
            self.status_bar.showMessage("All analyses are up to date.", 3000)
            return
        for a in stale:
            spec, _, _ = self.db.get_analysis_spec(a["analysis_id"])
            self._execute_and_show(spec)

    def _create_graph_from_active(self) -> None:
        self._flush_active_table()
        if not self._active_table:
            return
        scols, srows = spreadsheet_to_structured(self._active_table)
        rep = detect_pseudoreplication(scols, srows)
        gtype = "superplot" if rep.is_detected else "grouped_scatter"
        is_stale = False
        has_err = False
        if self._active_analysis_id:
            r = self.db.get_latest_run(self._active_analysis_id)
            if r:
                is_stale = r.is_stale
                has_err = r.status != "ok"
        gp = GraphSpec(
            graph_id="",
            project_id=self.project_id,
            table_id=self._active_table.table_id,
            analysis_id=self._active_analysis_id,
            name=f"Fig — {self._active_table.name}",
            graph_type=gtype,
            is_stale=is_stale,
        )
        self.db.save_graph(gp)
        linked = self.db.get_latest_run(self._active_analysis_id) if self._active_analysis_id else None
        self.graph_view.set_data(gp.name, scols, srows, is_stale=is_stale, has_error=has_err,
                                 preferred_type=gtype, linked_result=linked)
        self._refresh_tree()
        self.workspace_tabs.setCurrentIndex(3)

    def _open_graph(self, graph_id: str) -> None:
        gp = next((g for g in self.db.list_graphs(self.project_id) if g.graph_id == graph_id), None)
        if not gp:
            return
        tbl = self.db.get_table(gp.table_id)
        scols, srows = spreadsheet_to_structured(tbl)
        has_err = False
        linked = None
        if gp.analysis_id:
            linked = self.db.get_latest_run(gp.analysis_id)
            if linked and linked.status != "ok":
                has_err = True
        self.graph_view.set_data(gp.name, scols, srows, is_stale=gp.is_stale, has_error=has_err,
                                 preferred_type=gp.graph_type, linked_result=linked)
        self.workspace_tabs.setCurrentIndex(3)

    def _export_analysis_bundle(self, analysis_id: str) -> None:
        self._flush_active_table()
        try:
            res = self.db.assert_exportable(analysis_id)
        except ExportBlockedError as exc:
            QMessageBox.warning(self, "Publication export blocked", str(exc))
            return
        spec, _, _ = self.db.get_analysis_spec(analysis_id)
        tbl = self.db.get_table(spec.table_id)
        # Reconstruct the EXACT masked/sliced table used at run time (P1-11 fix)
        excl_set = {(int(r), int(c)) for r, c in tbl.excluded_cells}
        bounds = (res.provenance or {}).get("selection_bounds") or (spec.options or {}).get("selection_bounds")
        if bounds and len(bounds) == 4:
            r0, r1, c0, c1 = [int(x) for x in bounds]
            hi_c = min(c1 + 1, len(tbl.columns))
            sel_idx = list(range(c0, hi_c))
            id_roles = ("subject", "subunit", "offset", "label")
            prefix_idx = [i for i, col in enumerate(tbl.columns) if i not in sel_idx and col.role.value in id_roles]
            keep_idx = prefix_idx + sel_idx
            run_cols = [tbl.columns[i] for i in keep_idx]
            run_rows = [
                [None if (r, i) in excl_set else tbl.rows[r][i] for i in keep_idx]
                for r in range(r0, min(r1 + 1, len(tbl.rows)))
            ]
        else:
            run_cols = tbl.columns
            run_rows = [
                [None if (r, c) in excl_set else val for c, val in enumerate(row)]
                for r, row in enumerate(tbl.rows)
            ]
        rebuilt_sha = canonical_table_sha256(run_cols, run_rows)
        if rebuilt_sha != res.input_sha256:
            QMessageBox.critical(
                self,
                "Bundle integrity mismatch",
                f"Export aborted: reconstructed input SHA ({rebuilt_sha[:12]}) != run input SHA ({res.input_sha256[:12]}).",
            )
            return
        run_tbl = TableData(tbl.table_id, tbl.project_id, tbl.name, tbl.table_type, run_cols, run_rows)
        scols, srows = spreadsheet_to_structured(run_tbl, drop_missing_values=False)
        path, _ = QFileDialog.getSaveFileName(self, "Export reproducible ZIP bundle", f"{spec.name}.zip", "ZIP archive (*.zip)")
        if not path:
            return
        export_standalone_zip_bundle(path, spec, res, scols, srows)
        self.status_bar.showMessage(f"Exported standalone reproducible bundle to {path}", 5000)

    def closeEvent(self, event) -> None:
        self._flush_active_table()
        self.db.close()
        super().closeEvent(event)
