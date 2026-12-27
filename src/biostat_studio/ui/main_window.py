"""Main BioStat Studio desktop window (PySide6) — Spreadsheet-first Prism workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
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
    looks_like_header_row,
    transpose_matrix,
)
from biostat_studio.core.models import (
    AnalysisResult,
    AnalysisSpec,
    ColumnMeta,
    ColumnRole,
    ExportBlockedError,
    GraphSpec,
    LayoutSpec,
    TableData,
    TableType,
)
from biostat_studio.core.prism_pzfx import import_prism_pzfx
from biostat_studio.core.provenance import canonical_table_sha256, export_standalone_zip_bundle
from biostat_studio.core.service import BioStatService, summarize_by_biological_unit
from biostat_studio.ui.agent_center_view import AgentCenterView
from biostat_studio.ui.analyze_dialog import AnalyzeDialog
from biostat_studio.ui.plot_engine import build_default_graph_options
from biostat_studio.ui.graph_view import (
    GraphView,
    extract_stat_brackets,
    extract_stat_brackets_from_results,
    extract_verified_fit,
    infer_default_plot_type,
)
from biostat_studio.ui.layout_view import LayoutView
from biostat_studio.ui.new_table_dialog import NewTableDialog
from biostat_studio.ui.results_view import ResultsView
from biostat_studio.ui.table_model import BioStatTableModel
from biostat_studio.ui.table_view import BioStatTableView
from biostat_studio.ui.theme import apply_light_theme
from biostat_studio.validation.reference_cases import all_demo_tables


class MainWindow(QMainWindow):
    def __init__(self, db_path: str | Path | None = None) -> None:
        super().__init__()
        apply_light_theme()
        self.setWindowTitle("BioStat Studio v0.6 — Agent-Ready Biostatistics Platform")
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            init_w = min(1280, max(980, avail.width() - 40))
            init_h = min(800, max(640, avail.height() - 40))
            self.resize(init_w, init_h)
            self.move(
                avail.x() + max(0, (avail.width() - init_w) // 2),
                avail.y() + max(0, (avail.height() - init_h) // 2),
            )
        else:
            self.resize(1260, 780)

        self.runtime = detect_runtime()
        target_db = Path(db_path) if db_path else (DEFAULT_DATA_DIR / "biostat_workspace.sqlite")
        self.db = BioStatDatabase(target_db)
        self.service = BioStatService(self.db, runtime=self.runtime, default_actor="gui")
        self.project_id = self._ensure_project()
        self._active_table: TableData | None = None
        self._sheet_table_id: str | None = None
        self._active_analysis_id: str | None = None
        self._active_graph_id: str | None = None
        self._table_graph_state: dict[str, tuple[str, dict[str, Any]]] = {}
        self._suppress_save = False
        self._last_ws_fingerprint = ""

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
            self._highlight_tree_item("table", tables[0]["table_id"])

        self._last_ws_fingerprint = self.db.get_workspace_fingerprint(self.project_id)
        # Two-way external sync timer (picks up CLI/MCP agent edits & open_in_gui requests)
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(1500)
        self._sync_timer.timeout.connect(self._poll_external_workspace_changes)
        self._sync_timer.start()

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

        def add_btn(label: str, slot: Any, object_name: str = "", tooltip: str = "") -> QToolButton:
            btn = QToolButton()
            btn.setText(label)
            if object_name:
                btn.setObjectName(object_name)
            if tooltip:
                btn.setToolTip(tooltip)
            btn.clicked.connect(slot)
            tb.addWidget(btn)
            return btn

        add_btn("Import", self._import_file)
        add_btn("New table", self._new_table)
        add_btn("Paste", lambda: self._paste_to_sheet(with_headers=False), tooltip="Paste from Excel (auto-detects Row 1 headers, Ctrl+V)")
        add_btn("Row 1 → Hdr", self._promote_row1_headers, tooltip="Promote Row 1 cells to column headers")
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
        py_short = ".".join(self.runtime.python_version.split(".")[:2])
        self.runtime_pill = QLabel(f"Py {py_short} · {r_status} · Offline")
        self.runtime_pill.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.runtime_pill.setStyleSheet(
            f"background: #f8fafc; border: 1px solid #d8dee6; color: {r_color}; "
            f"border-radius: 10px; padding: 3px 8px; font-size: 11.5px; font-weight: 600;"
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
        self.project_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.project_tree.itemClicked.connect(self._on_tree_click)
        self.project_tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        llay.addWidget(self.project_tree, 1)
        left.setMinimumWidth(185)
        left.setMaximumWidth(285)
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

        # Dismissible 1-click header promotion bar
        self.header_hint_bar = QFrame()
        self.header_hint_bar.setStyleSheet(
            "background: #eef4fa; border: 1px solid #c3d7ea; border-radius: 6px; padding: 2px 6px;"
        )
        hlay = QHBoxLayout(self.header_hint_bar)
        hlay.setContentsMargins(8, 4, 8, 4)
        hlbl = QLabel("Row 1 looks like column headers.")
        hlbl.setStyleSheet("color: #1e4163; font-weight: 600; font-size: 12px;")
        btn_promote = QPushButton("Promote Row 1 → Headers")
        btn_promote.clicked.connect(self._promote_row1_headers)
        btn_dismiss = QPushButton("Dismiss")
        btn_dismiss.clicked.connect(lambda: self.header_hint_bar.setVisible(False))
        hlay.addWidget(hlbl, 1)
        hlay.addWidget(btn_promote)
        hlay.addWidget(btn_dismiss)
        self.header_hint_bar.setVisible(False)
        clay.addWidget(self.header_hint_bar)

        self.workspace_tabs = QTabWidget()
        self.workspace_tabs.setUsesScrollButtons(True)

        # Spreadsheet view (primary!)
        self.sheet_model = BioStatTableModel(editable=True, parent=self)
        self.sheet_model.tableMutated.connect(self._on_sheet_mutated)
        self.sheet_view = BioStatTableView(editable=True)
        self.sheet_view.setModel(self.sheet_model)
        self.sheet_view.analyzeSelectionRequested.connect(self._open_analyze_selection)
        self.sheet_view.headerLikeRowPasted.connect(self.header_hint_bar.setVisible)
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
        self.results_view.plotRequested.connect(self._plot_analysis_in_graph)
        self.workspace_tabs.addTab(self.results_view, "Results")

        # Graph view
        self.graph_view = GraphView()
        self.graph_view.graphChanged.connect(self._on_graph_changed)
        self.graph_view.analyzeRequested.connect(self._open_analyze_from_graph)
        self.workspace_tabs.addTab(self.graph_view, "Graph")

        # Multi-panel Figure Layout (A–D)
        self.layout_view = LayoutView()
        self.layout_view.layoutSaveRequested.connect(self._on_save_layout_requested)
        self.workspace_tabs.addTab(self.layout_view, "Layout (A–D)")

        # Agent Center (S12: Codex / Antigravity / Python API / CLI, permissions & audit)
        self.agent_center_view = AgentCenterView(self.db, self.runtime)
        self.agent_center_view.openTargetRequested.connect(self.navigate_to_target)
        self.workspace_tabs.addTab(self.agent_center_view, "Agent Center")

        clay.addWidget(self.workspace_tabs, 1)
        splitter.addWidget(center)
        splitter.setSizes([210, max(760, self.width() - 230)])
        self.setCentralWidget(splitter)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

    # ── Tree management ───────────────────────────────────────────────────
    def _highlight_tree_item(self, kind: str, obj_id: str) -> None:
        for i in range(self.project_tree.topLevelItemCount()):
            grp = self.project_tree.topLevelItem(i)
            for j in range(grp.childCount()):
                ch = grp.child(j)
                if ch.data(0, Qt.UserRole) == (kind, obj_id):
                    self.project_tree.setCurrentItem(ch)
                    return

    def _refresh_tree(self) -> None:
        cur_payload = None
        cur_it = self.project_tree.currentItem()
        if cur_it is not None:
            cur_payload = cur_it.data(0, Qt.UserRole)

        self.project_tree.clear()
        grp_tbl = QTreeWidgetItem(["Data tables"])
        grp_anl = QTreeWidgetItem(["Analyses"])
        grp_grp = QTreeWidgetItem(["Graphs"])
        grp_lay = QTreeWidgetItem(["Layouts"])
        for g in (grp_tbl, grp_anl, grp_grp, grp_lay):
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

        saved_layouts = self.db.list_layouts(self.project_id)
        for lay in saved_layouts:
            suffix = "  [STALE]" if lay.is_stale else ""
            it = QTreeWidgetItem([f"{lay.name}{suffix}"])
            it.setData(0, Qt.UserRole, ("layout", lay.layout_id))
            grp_lay.addChild(it)

        for g in (grp_tbl, grp_anl, grp_grp, grp_lay):
            g.setExpanded(True)
        if cur_payload:
            self._highlight_tree_item(cur_payload[0], cur_payload[1])
        self._refresh_layout_sources()
        self.layout_view.set_saved_layouts(saved_layouts)

    def _on_tree_context_menu(self, pos: Any) -> None:
        item = self.project_tree.itemAt(pos)
        if not item:
            return
        payload = item.data(0, Qt.UserRole)
        if not payload:
            return
        kind, obj_id = payload
        menu = QMenu(self)
        act_rename = menu.addAction("Rename…")
        act_rerun = menu.addAction("Re-run analysis") if kind == "analysis" else None
        act_remove = menu.addAction("Archive table…" if kind == "table" else "Remove…")
        chosen = menu.exec(self.project_tree.viewport().mapToGlobal(pos))
        if not chosen:
            return
        if chosen == act_rerun and kind == "analysis":
            self._rerun_analysis(obj_id)
            return
        if chosen == act_rename:
            old_name = item.text(0).split("  [")[0]
            new_name, ok = QInputDialog.getText(self, "Rename", "New name:", text=old_name)
            if ok and new_name.strip():
                clean = new_name.strip()
                if kind == "table":
                    self.db.rename_table(obj_id, clean)
                    if self._active_table and self._active_table.table_id == obj_id:
                        self._active_table = self.db.get_table(obj_id)
                        self._update_header_status(self._active_table)
                elif kind == "analysis":
                    self.db.rename_analysis(obj_id, clean)
                elif kind == "graph":
                    self.db.rename_graph(obj_id, clean)
                elif kind == "layout":
                    self.db.rename_layout(obj_id, clean)
                self._refresh_tree()
            return
        if chosen == act_remove:
            label = "Archive this table (snapshots stay immutable in SQLite)?" if kind == "table" else f"Remove this {kind}?"
            if QMessageBox.question(self, "Confirm", label) != QMessageBox.Yes:
                return
            if kind == "table":
                self.db.archive_table(obj_id)
                self._table_graph_state.pop(obj_id, None)
                if self._active_table and self._active_table.table_id == obj_id:
                    self._active_table = None
                    self._sheet_table_id = None
                    self._active_graph_id = None
                    self._active_analysis_id = None
                    remaining = self.db.list_tables(self.project_id)
                    if remaining:
                        self._load_table(remaining[0]["table_id"])
            elif kind == "analysis":
                self.db.delete_analysis(obj_id)
                if self._active_analysis_id == obj_id:
                    self._active_analysis_id = None
                    self.results_view.show_result(None)
            elif kind == "graph":
                self.db.delete_graph(obj_id)
                if self._active_graph_id == obj_id:
                    self._active_graph_id = None
            elif kind == "layout":
                self.db.delete_layout(obj_id)
            self._refresh_tree()

    def _verified_results_for_table(self, table_id: str) -> list[AnalysisResult]:
        out: list[AnalysisResult] = []
        for a in self.db.list_analyses(self.project_id):
            if a["table_id"] != table_id or a["is_stale"]:
                continue
            res = self.db.get_latest_run(a["analysis_id"])
            if res is not None and res.status == "ok" and not res.is_stale:
                out.append(res)
        return out

    def _refresh_layout_sources(self) -> None:
        sources: list[dict[str, Any]] = []
        analyses_by_tbl: dict[str, list[dict[str, Any]]] = {}
        for a in self.db.list_analyses(self.project_id):
            analyses_by_tbl.setdefault(a["table_id"], []).append(a)

        active_tables = self.db.list_tables(self.project_id)
        active_tbl_ids = {t["table_id"] for t in active_tables}

        # 1. Saved Graphs first (preserving user's chosen plot type, style, fit & brackets)
        for gp in self.db.list_graphs(self.project_id):
            if gp.table_id not in active_tbl_ids:
                continue
            tbl = self.db.get_table(gp.table_id)
            scols, srows = spreadsheet_to_structured(tbl)
            linked = self.db.get_latest_run(gp.analysis_id) if gp.analysis_id else None
            has_err = bool(linked and linked.status != "ok")
            g_title = gp.name if gp.name.lower().startswith("fig") else f"Fig: {gp.name}"
            res_pool = [linked, *self._verified_results_for_table(gp.table_id)]
            sources.append({
                "id": f"graph:{gp.graph_id}",
                "title": g_title,
                "cols": scols,
                "rows": srows,
                "ptype": gp.graph_type,
                "style": dict(gp.options or {}),
                "verified_fit": extract_verified_fit(linked),
                "stat_brackets": extract_stat_brackets_from_results(res_pool),
                "is_stale": gp.is_stale,
                "has_error": has_err,
            })

        # 2. Data tables as fallback sources
        for t in active_tables:
            tbl = self.db.get_table(t["table_id"])
            scols, srows = spreadsheet_to_structured(tbl)
            anls = analyses_by_tbl.get(t["table_id"], [])
            is_stale = any(a["is_stale"] for a in anls)
            has_err = any((self.db.get_latest_run(a["analysis_id"]) or type("X", (), {"status": "ok"})()).status != "ok" for a in anls)
            saved_state = self._table_graph_state.get(tbl.table_id)
            v_res = self._verified_results_for_table(tbl.table_id)
            if saved_state is not None:
                ptype, style = saved_state
            else:
                ptype = infer_default_plot_type(tbl.table_type, scols, srows)
                style = build_default_graph_options(tbl.name, tbl.table_type, scols, srows, ptype, available_results=v_res)
            sources.append({
                "id": t["table_id"],
                "title": f"Table: {tbl.name}",
                "cols": scols,
                "rows": srows,
                "ptype": ptype,
                "style": dict(style),
                "verified_fit": None,
                "stat_brackets": extract_stat_brackets_from_results(v_res),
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
        elif kind == "layout":
            self._flush_active_table()
            self._open_layout(obj_id)

    # ── Table lifecycle ───────────────────────────────────────────────────
    def _load_table(self, table_id: str) -> None:
        tbl = self.db.get_table(table_id)
        self._active_table = tbl
        # Reset active graph only when switching to a table that doesn't own it
        if self._active_graph_id:
            try:
                gp = self.db.get_graph(self._active_graph_id)
                if gp.table_id != table_id:
                    self._active_graph_id = None
            except KeyError:
                self._active_graph_id = None
        self._suppress_save = True
        try:
            self.sheet_model.load_table(
                tbl.columns,
                tbl.rows,
                clear_undo=True,
                excluded_cells=tbl.excluded_cells,
                table_type=tbl.table_type,
            )
            self._sheet_table_id = tbl.table_id
            if self.sheet_model.rowCount() >= 1 and self.sheet_model.columnCount() >= 1:
                self.sheet_view.setCurrentIndex(self.sheet_model.index(0, 0))
            self._refresh_structured_and_audit(tbl)
        finally:
            self._suppress_save = False
        self.header_hint_bar.setVisible(looks_like_header_row(tbl.rows))
        self.sheet_view.horizontalHeader().updateGeometry()
        self.sheet_view.horizontalHeader().viewport().update()
        self._update_header_status(tbl)
        self._highlight_tree_item("table", tbl.table_id)

    def _sync_sheet_to_table(self, tbl: TableData) -> None:
        """Ensure sheet_model/struct_model reflect `tbl` before reassigning `_active_table`."""
        if self._sheet_table_id == tbl.table_id:
            return
        if self._active_table is not None and self._sheet_table_id == self._active_table.table_id:
            self._flush_active_table()
        self._suppress_save = True
        try:
            self.sheet_model.load_table(tbl.columns, tbl.rows, clear_undo=True, excluded_cells=tbl.excluded_cells)
            self._sheet_table_id = tbl.table_id
            scols, srows = spreadsheet_to_structured(tbl, drop_missing_values=False)
            self.struct_model.load_table(scols, srows, clear_undo=True)
        finally:
            self._suppress_save = False
        self.sheet_view.horizontalHeader().updateGeometry()
        self.sheet_view.horizontalHeader().viewport().update()

    def _resolve_graph_state_for_table(
        self,
        tbl: TableData,
        scols: list[Any],
        srows: list[list[Any]],
        linked_res: AnalysisResult | None,
    ) -> tuple[str, dict[str, Any]]:
        if tbl.table_id in self._table_graph_state:
            return self._table_graph_state[tbl.table_id]
        # Prefer the active graph if it belongs to this table, otherwise latest saved graph for this table
        if self._active_graph_id:
            try:
                gp = self.db.get_graph(self._active_graph_id)
                if gp.table_id == tbl.table_id:
                    return gp.graph_type, dict(gp.options or {})
            except KeyError:
                pass
        tbl_graphs = [g for g in self.db.list_graphs(self.project_id) if g.table_id == tbl.table_id]
        if tbl_graphs:
            latest_gp = tbl_graphs[-1]
            return latest_gp.graph_type, dict(latest_gp.options or {})
        ptype = infer_default_plot_type(tbl.table_type, scols, srows, linked_result=linked_res)
        v_res = self._verified_results_for_table(tbl.table_id)
        return ptype, build_default_graph_options(
            tbl.name, tbl.table_type, scols, srows, ptype, linked_result=linked_res, available_results=v_res
        )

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
        if linked_res and linked_res.table_id != tbl.table_id:
            linked_res = None
        has_stale_anl = any(a["is_stale"] for a in self.db.list_analyses(self.project_id) if a["table_id"] == tbl.table_id)
        has_err_anl = bool(linked_res and linked_res.status != "ok")
        ptype, style_opts = self._resolve_graph_state_for_table(tbl, scols, srows, linked_res)
        self.graph_view.set_data(
            tbl.name,
            scols,
            srows,
            is_stale=has_stale_anl,
            has_error=has_err_anl,
            preferred_type=ptype,
            linked_result=linked_res,
            style_options=style_opts,
            available_results=self._verified_results_for_table(tbl.table_id),
        )

    def _on_graph_changed(self, ptype: str, style: dict[str, Any]) -> None:
        if not self._active_table:
            return
        tid = self._active_table.table_id
        self._table_graph_state[tid] = (ptype, dict(style))
        target_gp: GraphSpec | None = None
        if self._active_graph_id:
            try:
                gp = self.db.get_graph(self._active_graph_id)
                if gp.table_id == tid:
                    target_gp = gp
            except KeyError:
                self._active_graph_id = None
        if target_gp is None:
            tbl_graphs = [g for g in self.db.list_graphs(self.project_id) if g.table_id == tid]
            if len(tbl_graphs) == 1:
                target_gp = tbl_graphs[0]
        if target_gp is not None:
            target_gp.graph_type = ptype
            target_gp.options = dict(style)
            self.db.save_graph(target_gp)
        self._refresh_layout_sources()

    def _update_header_status(self, tbl: TableData) -> None:
        self.table_banner.setText(f"{tbl.name}  ·  {tbl.table_type.value}")
        self.status_bar.showMessage(
            f"Rows: {tbl.row_count}  |  Cols: {tbl.col_count}  |  Rev: {tbl.revision}  |  "
            f"SHA-256: {tbl.data_sha256[:12]}  |  Blank ≠ 0 enforced  |  Initial snapshot locked in SQLite (rev 1)"
        )

    def _on_sheet_mutated(self, _reason: str) -> None:
        if self._suppress_save or self._active_table is None:
            return
        self._save_timer.start()

    def _flush_active_table(self) -> None:
        if self._active_table is None or self._sheet_table_id != self._active_table.table_id:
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
    def _paste_to_sheet(self, with_headers: bool = False) -> None:
        if not self._active_table:
            return
        self.workspace_tabs.setCurrentIndex(0)
        self.sheet_view.paste_from_clipboard(with_headers=with_headers)

    def _promote_row1_headers(self) -> None:
        if not self._active_table:
            return
        self.sheet_model.promote_first_row_to_headers()
        self.sheet_view.horizontalHeader().updateGeometry()
        self.sheet_view.horizontalHeader().viewport().update()
        self.header_hint_bar.setVisible(False)
        self._flush_active_table()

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
            table_type=self._active_table.table_type,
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
            table_type=self._active_table.table_type,
            parent=self,
        )
        if dlg.exec():
            spec = dlg.get_spec()
            if spec is not None:
                saved = self.db.save_analysis_spec(spec)
                self._execute_and_show(saved)

    def _summarize_by_biological_unit(
        self,
        scols: list[ColumnMeta],
        srows: list[list[Any]],
        spec: AnalysisSpec,
    ) -> tuple[list[ColumnMeta], list[list[Any]], dict[str, Any] | None]:
        return summarize_by_biological_unit(scols, srows, spec)

    def _execute_and_show(self, spec: AnalysisSpec) -> None:
        res = self.service.execute_analysis_spec(spec, actor="gui", enforce_guards=False)
        self._active_analysis_id = spec.analysis_id
        self._refresh_tree()
        self._highlight_tree_item("analysis", spec.analysis_id)
        self.results_view.show_result(res)
        self.agent_center_view.refresh()
        self._last_ws_fingerprint = self.db.get_workspace_fingerprint(self.project_id)
        self.workspace_tabs.setCurrentIndex(2)

    def _open_analysis(self, analysis_id: str) -> None:
        self._active_analysis_id = analysis_id
        res = self.db.get_latest_run(analysis_id)
        self.results_view.show_result(res)
        self._highlight_tree_item("analysis", analysis_id)
        self.workspace_tabs.setCurrentIndex(2)

    def _plot_analysis_in_graph(self, analysis_id: str) -> None:
        spec, is_stale, _rid = self.db.get_analysis_spec(analysis_id)
        res = self.db.get_latest_run(analysis_id)
        tbl = self.db.get_table(spec.table_id)
        self._sync_sheet_to_table(tbl)
        self._active_table = tbl
        self._active_analysis_id = analysis_id
        scols, srows = spreadsheet_to_structured(tbl)
        v_res = self._verified_results_for_table(tbl.table_id)
        gtype = infer_default_plot_type(tbl.table_type, scols, srows, linked_result=res)
        base_opts = build_default_graph_options(
            tbl.name, tbl.table_type, scols, srows, gtype, linked_result=res, available_results=v_res
        )
        style_opts = {**base_opts, **dict(self._table_graph_state.get(tbl.table_id, ("", {}))[1])}
        if res and res.method_id == "nonlinear_regression":
            mname = str(res.metrics.get("model", "")).lower()
            if "exp" in mname:
                style_opts["fit_mode"] = "exp_decay"
            elif "linear" in mname:
                style_opts["fit_mode"] = "linear"
            else:
                style_opts["fit_mode"] = "ll4"
        elif res and res.method_id == "dose_response":
            style_opts["fit_mode"] = "ll4"
        if extract_stat_brackets(res):
            style_opts["show_brackets"] = True
        has_err = bool(res and res.status != "ok")

        # Update existing linked graph or create one
        existing = [g for g in self.db.list_graphs(self.project_id) if g.analysis_id == analysis_id]
        gp = existing[-1] if existing else GraphSpec(
            graph_id="",
            project_id=self.project_id,
            table_id=tbl.table_id,
            analysis_id=analysis_id,
            name=f"Fig — {spec.name}",
            graph_type=gtype,
            options=style_opts,
            is_stale=is_stale,
        )
        gp.graph_type = gtype
        gp.options = style_opts
        gp.is_stale = is_stale
        saved_gp = self.db.save_graph(gp)
        self._active_graph_id = saved_gp.graph_id
        self._table_graph_state[tbl.table_id] = (gtype, dict(style_opts))
        self.graph_view.set_data(
            saved_gp.name,
            scols,
            srows,
            is_stale=is_stale,
            has_error=has_err,
            preferred_type=gtype,
            linked_result=res,
            style_options=style_opts,
            available_results=self._verified_results_for_table(tbl.table_id),
        )
        self._refresh_tree()
        self._highlight_tree_item("graph", saved_gp.graph_id)
        self.workspace_tabs.setCurrentIndex(3)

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
        tbl = self._active_table
        scols, srows = spreadsheet_to_structured(tbl)
        linked = self.db.get_latest_run(self._active_analysis_id) if self._active_analysis_id else None
        if linked and linked.table_id != tbl.table_id:
            linked = None
        is_stale = bool(linked.is_stale) if linked else False
        has_err = bool(linked and linked.status != "ok")

        v_res = self._verified_results_for_table(tbl.table_id)
        if tbl.table_id in self._table_graph_state:
            gtype, prev_opts = self._table_graph_state[tbl.table_id]
            base_opts = build_default_graph_options(
                tbl.name, tbl.table_type, scols, srows, gtype, linked_result=linked, available_results=v_res
            )
            style_opts = {**base_opts, **dict(prev_opts)}
        else:
            gtype = infer_default_plot_type(tbl.table_type, scols, srows, linked_result=linked)
            style_opts = build_default_graph_options(
                tbl.name, tbl.table_type, scols, srows, gtype, linked_result=linked, available_results=v_res
            )

        gp = GraphSpec(
            graph_id="",
            project_id=self.project_id,
            table_id=tbl.table_id,
            analysis_id=linked.analysis_id if linked else None,
            name=f"Fig — {tbl.name}",
            graph_type=gtype,
            options=dict(style_opts),
            is_stale=is_stale,
        )
        saved_gp = self.db.save_graph(gp)
        self._active_graph_id = saved_gp.graph_id
        self._table_graph_state[tbl.table_id] = (gtype, dict(style_opts))
        self.graph_view.set_data(
            saved_gp.name,
            scols,
            srows,
            is_stale=is_stale,
            has_error=has_err,
            preferred_type=gtype,
            linked_result=linked,
            style_options=style_opts,
            available_results=self._verified_results_for_table(tbl.table_id),
        )
        self._refresh_tree()
        self._highlight_tree_item("graph", saved_gp.graph_id)
        self.workspace_tabs.setCurrentIndex(3)

    def _open_graph(self, graph_id: str) -> None:
        try:
            gp = self.db.get_graph(graph_id)
        except KeyError:
            return
        tbl = self.db.get_table(gp.table_id)
        self._sync_sheet_to_table(tbl)
        self._active_table = tbl
        self._active_graph_id = gp.graph_id
        self._table_graph_state[tbl.table_id] = (gp.graph_type, dict(gp.options or {}))
        scols, srows = spreadsheet_to_structured(tbl)
        has_err = False
        linked = None
        if gp.analysis_id:
            linked = self.db.get_latest_run(gp.analysis_id)
            if linked and linked.status != "ok":
                has_err = True
        self.graph_view.set_data(
            gp.name,
            scols,
            srows,
            is_stale=gp.is_stale,
            has_error=has_err,
            preferred_type=gp.graph_type,
            linked_result=linked,
            style_options=dict(gp.options or {}),
            available_results=self._verified_results_for_table(tbl.table_id),
        )
        self._update_header_status(tbl)
        self._highlight_tree_item("graph", gp.graph_id)
        self.workspace_tabs.setCurrentIndex(3)

    def _open_analyze_from_graph(self) -> None:
        self._flush_active_table()
        if not self._active_table:
            return
        tbl = self._active_table
        scols, srows = spreadsheet_to_structured(tbl, drop_missing_values=False)
        dlg = AnalyzeDialog(
            project_id=self.project_id,
            table_id=tbl.table_id,
            table_name=tbl.name,
            structured_cols=scols,
            structured_rows=srows,
            runtime=self.runtime,
            table_type=tbl.table_type,
            parent=self,
        )
        if dlg.exec():
            spec = dlg.get_spec()
            if spec is not None:
                saved = self.db.save_analysis_spec(spec)
                self._execute_and_show(saved)
                res = self.db.get_latest_run(saved.analysis_id)
                if res is not None and res.status == "ok":
                    self._plot_analysis_in_graph(saved.analysis_id)

    def _export_analysis_bundle(self, analysis_id: str) -> None:
        self._flush_active_table()
        try:
            res = self.db.assert_exportable(analysis_id)
        except ExportBlockedError as exc:
            QMessageBox.warning(self, "Publication export blocked", str(exc))
            return
        spec, _, _ = self.db.get_analysis_spec(analysis_id)
        tbl = self.db.get_table(spec.table_id)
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
        scols, srows, _bio_warn = self._summarize_by_biological_unit(scols, srows, spec)
        path, _ = QFileDialog.getSaveFileName(self, "Export reproducible ZIP bundle", f"{spec.name}.zip", "ZIP archive (*.zip)")
        if not path:
            return
        export_standalone_zip_bundle(path, spec, res, scols, srows)
        self.status_bar.showMessage(f"Exported standalone reproducible bundle to {path}", 5000)

    def _open_layout(self, layout_id: str) -> None:
        try:
            lay = self.db.get_layout(layout_id)
        except KeyError:
            return
        self._refresh_layout_sources()
        self.layout_view.set_saved_layouts(self.db.list_layouts(self.project_id), select_id=lay.layout_id)
        self.layout_view.load_layout_spec(lay)
        self._highlight_tree_item("layout", lay.layout_id)
        self.workspace_tabs.setCurrentIndex(4)

    def _on_save_layout_requested(self, layout_id: str, grid: tuple[int, int], panel_ids: list[str]) -> None:
        lopts = self.layout_view.current_layout_options()
        if layout_id:
            try:
                existing = self.db.get_layout(layout_id)
                existing.grid = (int(grid[0]), int(grid[1]))
                existing.panel_ids = list(panel_ids)
                existing.options = dict(lopts)
                existing.is_stale = False
                saved = self.db.save_layout(existing)
                self._refresh_tree()
                self.layout_view.set_saved_layouts(self.db.list_layouts(self.project_id), select_id=saved.layout_id)
                self.status_bar.showMessage(f"Saved layout '{saved.name}' (rev {saved.revision}).", 4000)
                return
            except KeyError:
                pass
        name, ok = QInputDialog.getText(self, "Save layout", "Layout name:", text=f"Figure Layout {len(self.db.list_layouts(self.project_id)) + 1}")
        if not ok or not name.strip():
            return
        saved = self.db.save_layout(LayoutSpec("", self.project_id, name.strip(), (int(grid[0]), int(grid[1])), list(panel_ids), options=dict(lopts)))
        self._refresh_tree()
        self.layout_view.set_saved_layouts(self.db.list_layouts(self.project_id), select_id=saved.layout_id)
        self.status_bar.showMessage(f"Saved layout '{saved.name}' (rev {saved.revision}).", 4000)

    def navigate_to_target(self, target_type: str, target_id: str = "") -> None:
        t = str(target_type or "").lower().strip()
        if t == "table" and target_id:
            self._load_table(target_id)
            self.workspace_tabs.setCurrentIndex(0)
        elif t == "analysis" and target_id:
            self._open_analysis(target_id)
        elif t == "graph" and target_id:
            self._open_graph(target_id)
        elif t == "layout" and target_id:
            self._open_layout(target_id)
        elif t == "agent_center":
            self.agent_center_view.refresh()
            self.workspace_tabs.setCurrentIndex(5)

    def _poll_external_workspace_changes(self) -> None:
        if self._save_timer.isActive():
            return
        try:
            nav_reqs = self.db.pop_gui_navigation_requests()
            fp = self.db.get_workspace_fingerprint(self.project_id)
        except Exception:
            return
        changed = fp != self._last_ws_fingerprint
        if changed:
            self._last_ws_fingerprint = fp
            self._refresh_tree()
            if self._active_table is not None:
                try:
                    fresh_tbl = self.db.get_table(self._active_table.table_id)
                    if fresh_tbl.data_sha256 != self._active_table.data_sha256 or fresh_tbl.revision != self._active_table.revision:
                        self._load_table(fresh_tbl.table_id)
                except KeyError:
                    pass
            if self._active_graph_id:
                try:
                    gp = self.db.get_graph(self._active_graph_id)
                    tbl = self.db.get_table(gp.table_id)
                    scols, srows = spreadsheet_to_structured(tbl)
                    linked = self.db.get_latest_run(gp.analysis_id) if gp.analysis_id else None
                    self.graph_view.set_data(
                        gp.name,
                        scols,
                        srows,
                        is_stale=gp.is_stale,
                        has_error=bool(linked and linked.status != "ok"),
                        preferred_type=gp.graph_type,
                        linked_result=linked,
                        style_options=dict(gp.options or {}),
                        available_results=self._verified_results_for_table(tbl.table_id),
                    )
                except KeyError:
                    self._active_graph_id = None
            if self._active_analysis_id:
                try:
                    self.results_view.show_result(self.db.get_latest_run(self._active_analysis_id))
                except KeyError:
                    pass
            self.agent_center_view.refresh()
            self.status_bar.showMessage("Synced external agent changes.", 4000)

        for req in nav_reqs:
            self.navigate_to_target(str(req.get("target_type", "")), str(req.get("target_id", "")))

    def closeEvent(self, event) -> None:
        self._sync_timer.stop()
        self._flush_active_table()
        self.db.close()
        super().closeEvent(event)
