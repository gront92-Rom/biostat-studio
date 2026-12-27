"""BioStat Agent Center tab — connection snippets, permission switches, and audit log."""

from __future__ import annotations

import json
import sys
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from biostat_studio.core.config import RuntimeEnvironment
from biostat_studio.core.database import BioStatDatabase
from biostat_studio.core.models import AgentPermissions


class AgentCenterView(QWidget):
    """Unified Agent Center for Codex, Antigravity, Python API, and CLI."""

    openTargetRequested = Signal(str, str)  # target_type, target_id
    permissionsChanged = Signal(dict)

    def __init__(self, db: BioStatDatabase, runtime: RuntimeEnvironment, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self.runtime = runtime
        self._events: list[dict[str, Any]] = []
        self._suppress_perm = False

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # Header + runtime summary
        hdr_row = QHBoxLayout()
        title = QLabel("BioStat Agent Center")
        title.setStyleSheet("font-size: 16px; font-weight: 700; color: #16202a;")
        hdr_row.addWidget(title)
        hdr_row.addStretch(1)
        py_short = ".".join(self.runtime.python_version.split(".")[:2])
        r_txt = "R ready" if self.runtime.rscript_exe else "R missing"
        self.runtime_lbl = QLabel(f"Workspace: {self.db.db_path.name}  ·  Py {py_short} · {r_txt} · 17 MCP tools")
        self.runtime_lbl.setStyleSheet("color: #475569; font-size: 12px;")
        self.runtime_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.runtime_lbl.setMinimumWidth(80)
        self.runtime_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        hdr_row.addWidget(self.runtime_lbl, 1)
        root.addLayout(hdr_row)

        # Connection cards row
        cards_row = QHBoxLayout()
        cards_row.setSpacing(8)
        cards_row.addWidget(self._make_card(
            "Codex (MCP)",
            "stdio / HTTP · 17 tools",
            "Copy Codex TOML",
            self._codex_snippet,
            "#0072B2",
        ))
        cards_row.addWidget(self._make_card(
            "Antigravity (MCP)",
            "stdio / HTTP · image preview",
            "Copy Antigravity JSON",
            self._antigravity_snippet,
            "#1f7a68",
        ))
        cards_row.addWidget(self._make_card(
            "Python API",
            "Headless BioStatService",
            "Copy Python snippet",
            self._python_snippet,
            "#6f5b9e",
        ))
        cards_row.addWidget(self._make_card(
            "CLI",
            "JSON stdout · batch jobs",
            "Copy CLI example",
            self._cli_snippet,
            "#c28538",
        ))
        root.addLayout(cards_row)

        # Permissions panel (compact 3-row × 2-col grid to fit standard monitors)
        perm_box = QGroupBox("Agent permissions (enforced on Python API, CLI && MCP)")
        play = QGridLayout(perm_box)
        play.setHorizontalSpacing(14)
        play.setVerticalSpacing(5)
        self.chk_read = QCheckBox("Read datasets")
        self.chk_run = QCheckBox("Run statistical analysis")
        self.chk_graphs = QCheckBox("Create && edit graphs/layouts")
        self.chk_export = QCheckBox("Export figures")
        self.chk_modify_raw = QCheckBox("Modify original datasets (forbidden by default)")
        self.chk_modify_raw.setStyleSheet("color: #8f2f21; font-weight: 600; background: transparent;")

        for ck in (self.chk_read, self.chk_run, self.chk_graphs, self.chk_export):
            ck.stateChanged.connect(self._on_perm_changed)
        play.addWidget(self.chk_read, 0, 0)
        play.addWidget(self.chk_run, 0, 1)
        play.addWidget(self.chk_graphs, 1, 0)
        play.addWidget(self.chk_export, 1, 1)

        self.chk_modify_raw.stateChanged.connect(self._on_perm_changed)
        danger_pill = QFrame()
        danger_pill.setObjectName("dangerPermPill")
        danger_pill.setStyleSheet(
            "QFrame#dangerPermPill { background: #fff5f5; border: 1px solid #f5c2c7; border-radius: 6px; }"
        )
        dlay = QHBoxLayout(danger_pill)
        dlay.setContentsMargins(8, 3, 8, 3)
        dlay.addWidget(self.chk_modify_raw)
        play.addWidget(danger_pill, 2, 0, 1, 2, Qt.AlignLeft)
        play.setColumnStretch(2, 1)
        root.addWidget(perm_box)

        # Activity Log
        log_box = QGroupBox("Activity log && reproducibility audit")
        llay = QVBoxLayout(log_box)
        flt = QHBoxLayout()
        flt.addWidget(QLabel("Actor:"))
        self.actor_filter = QComboBox()
        for val in ("all", "mcp", "cli", "python_api", "gui"):
            self.actor_filter.addItem(val, val)
        self.actor_filter.currentIndexChanged.connect(self.refresh)
        flt.addWidget(self.actor_filter)

        flt.addWidget(QLabel("Status:"))
        self.status_filter = QComboBox()
        for val in ("all", "ok", "warning", "blocked", "error"):
            self.status_filter.addItem(val, val)
        self.status_filter.currentIndexChanged.connect(self.refresh)
        flt.addWidget(self.status_filter)

        flt.addStretch(1)
        self.btn_open_target = QPushButton("Open target")
        self.btn_open_target.clicked.connect(self._open_selected_target)
        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self.refresh)
        flt.addWidget(self.btn_open_target)
        flt.addWidget(self.btn_refresh)
        llay.addLayout(flt)

        self.log_table = QTableWidget(0, 7)
        self.log_table.setMinimumWidth(420)
        self.log_table.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.log_table.setHorizontalHeaderLabels(["Time (UTC)", "Actor", "Tool", "Target", "Status", "ms", "Summary"])
        self.log_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Fixed)
        self.log_table.setColumnWidth(4, 86)
        self.log_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        self.log_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.log_table.setSelectionMode(QTableWidget.SingleSelection)
        self.log_table.currentCellChanged.connect(self._show_selected_detail)
        llay.addWidget(self.log_table, 1)

        self.detail_box = QPlainTextEdit()
        self.detail_box.setReadOnly(True)
        self.detail_box.setMaximumHeight(110)
        self.detail_box.setPlaceholderText("Select an activity log row to inspect parameters, warnings, and client metadata.")
        llay.addWidget(self.detail_box)

        root.addWidget(log_box, 1)

        self._load_permissions()
        self.refresh()

    def _make_card(self, title: str, subtitle: str, btn_text: str, snippet_fn: Any, accent: str) -> QGroupBox:
        box = QGroupBox(title)
        box.setMinimumWidth(150)
        box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        box.setStyleSheet(f"QGroupBox {{ border: 1px solid #cbd5e1; border-top: 3px solid {accent}; border-radius: 6px; padding: 8px; background: #ffffff; }} QGroupBox::title {{ color: {accent}; font-weight: 700; }}")
        lay = QVBoxLayout(box)
        lay.setSpacing(5)
        sub = QLabel(subtitle)
        sub.setStyleSheet("color: #475569; font-size: 11.5px;")
        sub.setWordWrap(True)
        lay.addWidget(sub)
        status = QLabel("Ready (manual copy)")
        status.setStyleSheet("color: #64748b; font-size: 11px;")
        lay.addWidget(status)
        btn = QPushButton(btn_text)
        btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        btn.setMinimumWidth(110)
        btn.clicked.connect(lambda: self._copy_snippet(snippet_fn(), status))
        lay.addWidget(btn)
        return box

    def _copy_snippet(self, text: str, status_lbl: QLabel) -> None:
        QApplication.clipboard().setText(text)
        status_lbl.setText("Copied to clipboard")
        status_lbl.setStyleSheet("color: #1f7a68; font-size: 11px; font-weight: 600;")

    def _py_path(self) -> str:
        return sys.executable.replace("\\", "/")

    def _db_path(self) -> str:
        return str(self.db.db_path).replace("\\", "/")

    def _codex_snippet(self) -> str:
        return (
            "[mcp_servers.biostat]\n"
            f'command = "{self._py_path()}"\n'
            f'args = ["-m", "biostat_studio.mcp_server", "--db", "{self._db_path()}", "--client", "codex"]\n'
            "tool_timeout_sec = 600\n"
        )

    def _antigravity_snippet(self) -> str:
        return json.dumps({
            "mcpServers": {
                "biostat": {
                    "command": self._py_path(),
                    "args": ["-m", "biostat_studio.mcp_server", "--db", self._db_path(), "--client", "antigravity"],
                }
            }
        }, indent=2)

    def _python_snippet(self) -> str:
        return (
            "from biostat_studio.api import BioStatService\n"
            f'with BioStatService(r"{self.db.db_path}") as svc:\n'
            "    print(svc.list_projects())\n"
        )

    def _cli_snippet(self) -> str:
        return f'"{self._py_path()}" -m biostat_studio.cli --db "{self._db_path()}" --pretty projects'

    def _load_permissions(self) -> None:
        perms = self.db.get_agent_permissions()
        self._suppress_perm = True
        try:
            self.chk_read.setChecked(perms.read_datasets)
            self.chk_run.setChecked(perms.run_analysis)
            self.chk_graphs.setChecked(perms.edit_graphs)
            self.chk_export.setChecked(perms.export_figures)
            self.chk_modify_raw.setChecked(perms.modify_original_datasets)
        finally:
            self._suppress_perm = False

    def _on_perm_changed(self) -> None:
        if self._suppress_perm:
            return
        perms = AgentPermissions(
            read_datasets=self.chk_read.isChecked(),
            run_analysis=self.chk_run.isChecked(),
            edit_graphs=self.chk_graphs.isChecked(),
            export_figures=self.chk_export.isChecked(),
            modify_original_datasets=self.chk_modify_raw.isChecked(),
        )
        saved = self.db.set_agent_permissions(perms)
        self.permissionsChanged.emit(saved.to_dict())

    def refresh(self) -> None:
        self._load_permissions()
        af = str(self.actor_filter.currentData() or "all")
        sf = str(self.status_filter.currentData() or "all")
        self._events = self.db.list_audit_logs(limit=200, actor_filter=af, status_filter=sf)
        self.log_table.setRowCount(len(self._events))
        for i, ev in enumerate(self._events):
            ts = str(ev.get("timestamp_utc", "")).replace("T", " ").replace("+00:00", "")
            tgt = f"{ev.get('target_type', '')}:{ev.get('target_id', '')}".strip(":")
            vals = [
                ts,
                str(ev.get("actor", "")),
                str(ev.get("tool_name", "")),
                tgt,
                str(ev.get("status", "")),
                f"{float(ev.get('duration_ms', 0.0)):.0f}",
                str(ev.get("summary", "")),
            ]
            for j, v in enumerate(vals):
                it = QTableWidgetItem("" if j == 4 else v)
                it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.log_table.setItem(i, j, it)
                if j == 4:
                    st_l = v.lower()
                    if st_l in ("blocked", "error"):
                        fg = "#b42318"
                    elif st_l == "warning":
                        fg = "#9a6700"
                    elif st_l in ("ok", "ready"):
                        fg = "#1f7a68"
                    else:
                        fg = "#334155"
                    badge = QLabel(v)
                    badge.setAlignment(Qt.AlignCenter)
                    badge.setStyleSheet(f"color: {fg}; font-weight: 600; background: transparent; padding: 0 6px;")
                    self.log_table.setCellWidget(i, j, badge)

    def _show_selected_detail(self, row: int, *_args: Any) -> None:
        if 0 <= row < len(self._events):
            self.detail_box.setPlainText(json.dumps(self._events[row], ensure_ascii=False, indent=2, default=str))
        else:
            self.detail_box.clear()

    def _open_selected_target(self) -> None:
        row = self.log_table.currentRow()
        if not (0 <= row < len(self._events)):
            return
        ev = self._events[row]
        t_type = str(ev.get("target_type", "") or "")
        t_id = str(ev.get("target_id", "") or "")
        if t_type and t_id:
            self.openTargetRequested.emit(t_type, t_id)
