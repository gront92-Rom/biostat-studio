"""Original clean scientific light theme (Fusion + explicit QPalette + QSS) for BioStat Studio.

Explicitly overrides Windows 11 Dark Mode native palettes so cells, headers,
dropdown popups, menus, and trees ALWAYS render crisp dark text on light surfaces.
"""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

APP_QSS = """
QWidget {
    color: #16202a;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}

QMainWindow, QDialog, QMessageBox {
    background-color: #f4f6f9;
    color: #16202a;
}

QLabel {
    color: #16202a;
    background-color: transparent;
}

QToolTip {
    background-color: #1e293b;
    color: #f8fafc;
    border: 1px solid #334155;
    padding: 4px 8px;
}

QToolBar {
    background-color: #ffffff;
    border-bottom: 1px solid #d8dee6;
    spacing: 3px;
    padding: 4px 6px;
}

QToolBar QToolButton {
    background-color: #f8fafc;
    color: #1e293b;
    border: 1px solid #d8dee6;
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 12px;
    font-weight: 500;
}

QToolBar QToolButton:hover {
    background-color: #ebf2f7;
    border-color: #9cb2c9;
}

QToolBar QToolButton:pressed {
    background-color: #dce8f2;
}

QToolBar QToolButton:disabled {
    background-color: #f1f5f9;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QToolBar QToolButton#primaryBtn {
    background-color: #1f7a68;
    color: #ffffff;
    border-color: #1a6657;
    font-weight: 600;
}

QToolBar QToolButton#primaryBtn:hover {
    background-color: #196455;
}

QTreeWidget, QListWidget {
    background-color: #ffffff;
    color: #16202a;
    border: 1px solid #d8dee6;
    border-radius: 8px;
    padding: 4px;
    outline: none;
}

QTreeWidget::item, QListWidget::item {
    color: #16202a;
    padding: 5px 6px;
    border-radius: 4px;
}

QTreeWidget::item:selected, QListWidget::item:selected {
    background-color: #e4f0ed;
    color: #104238;
    font-weight: 600;
}

QTreeWidget::item:hover:!selected, QListWidget::item:hover:!selected {
    background-color: #f1f5f9;
    color: #16202a;
}

QTableView, QTableWidget {
    background-color: #ffffff;
    alternate-background-color: #f3f7fb;
    color: #16202a;
    gridline-color: #cbd5e1;
    border: 1px solid #d8dee6;
    border-radius: 6px;
    selection-background-color: #cbe7e0;
    selection-color: #0b2e27;
    font-family: "Segoe UI", "Consolas", sans-serif;
    font-size: 13px;
}

QTableView::item, QTableWidget::item {
    color: #16202a;
    padding: 2px 6px;
}

QTableView::item:selected, QTableWidget::item:selected {
    background-color: #cbe7e0;
    color: #0b2e27;
}

QTableCornerButton::section {
    background-color: #eef2f6;
    border: none;
    border-right: 1px solid #d2dbe4;
    border-bottom: 1px solid #c6d0db;
}

QHeaderView::section {
    background-color: #eef2f6;
    color: #1e293b;
    border: none;
    border-right: 1px solid #d2dbe4;
    border-bottom: 1px solid #c6d0db;
    padding: 5px 8px;
    font-weight: 600;
}

QTabWidget::pane {
    background-color: #ffffff;
    border: 1px solid #d8dee6;
    border-radius: 8px;
    top: -1px;
}

QTabBar::tab {
    background-color: #e9eef3;
    color: #3d4f63;
    border: 1px solid #d8dee6;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 14px;
    margin-right: 3px;
    font-weight: 500;
}

QTabBar::tab:selected {
    background-color: #ffffff;
    color: #16202a;
    font-weight: 600;
}

QPushButton {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 6px 14px;
    color: #1e293b;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #f1f5f9;
    color: #0f172a;
}

QPushButton:disabled {
    background-color: #f1f5f9;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton#primaryAction {
    background-color: #1f7a68;
    border-color: #1a6657;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#primaryAction:hover {
    background-color: #186253;
    color: #ffffff;
}

QComboBox, QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 22px;
    color: #16202a;
    selection-background-color: #cbe7e0;
    selection-color: #0b2e27;
}

QComboBox:hover {
    border-color: #94a3b8;
}

QComboBox QAbstractItemView {
    background-color: #ffffff;
    color: #16202a;
    border: 1px solid #94a3b8;
    selection-background-color: #e4f0ed;
    selection-color: #104238;
    outline: none;
    padding: 2px;
}

QComboBox QAbstractItemView::item {
    background-color: #ffffff;
    color: #16202a;
    min-height: 24px;
    padding: 3px 8px;
}

QComboBox QAbstractItemView::item:selected,
QComboBox QAbstractItemView::item:hover {
    background-color: #e4f0ed;
    color: #104238;
}

QMenu {
    background-color: #ffffff;
    color: #16202a;
    border: 1px solid #cbd5e1;
    padding: 4px;
}

QMenu::item {
    background-color: transparent;
    color: #16202a;
    padding: 5px 18px 5px 12px;
    border-radius: 4px;
}

QMenu::item:selected {
    background-color: #e4f0ed;
    color: #104238;
}

QMenu::item:disabled {
    color: #94a3b8;
}

QMenu::separator {
    height: 1px;
    background-color: #e2e8f0;
    margin: 4px 6px;
}

QScrollArea {
    background-color: transparent;
    border: none;
}

QGroupBox {
    background-color: #ffffff;
    color: #16202a;
    border: 1px solid #d8dee6;
    border-radius: 8px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
}

QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 5px;
    color: #2d6491;
}

QStatusBar {
    background-color: #ffffff;
    border-top: 1px solid #d8dee6;
    color: #4b5d70;
    font-size: 12px;
}
"""

ROLE_BADGE_COLORS = {
    "value": "#1f7a68",
    "group": "#2d6491",
    "factor": "#4a78a8",
    "subject": "#b8761c",
    "subunit": "#8f5b9e",
    "time_or_dose": "#357a99",
    "offset": "#7f6342",
    "covariate": "#5b6c7d",
    "label": "#64748b",
}


def build_light_palette() -> QPalette:
    """Build an explicit light QPalette immune to OS Dark Mode inheritance."""
    pal = QPalette()
    active_map = {
        QPalette.Window: "#f4f6f9",
        QPalette.WindowText: "#16202a",
        QPalette.Base: "#ffffff",
        QPalette.AlternateBase: "#f3f7fb",
        QPalette.Text: "#16202a",
        QPalette.Button: "#ffffff",
        QPalette.ButtonText: "#1e293b",
        QPalette.BrightText: "#ffffff",
        QPalette.ToolTipBase: "#1e293b",
        QPalette.ToolTipText: "#f8fafc",
        QPalette.Highlight: "#cbe7e0",
        QPalette.HighlightedText: "#0b2e27",
        QPalette.Link: "#2d6491",
        QPalette.LinkVisited: "#6f5b9e",
        QPalette.PlaceholderText: "#64748b",
        QPalette.Light: "#ffffff",
        QPalette.Midlight: "#eef2f6",
        QPalette.Mid: "#94a3b8",
        QPalette.Dark: "#475569",
        QPalette.Shadow: "#334155",
    }
    for role, hex_color in active_map.items():
        c = QColor(hex_color)
        pal.setColor(QPalette.Active, role, c)
        pal.setColor(QPalette.Inactive, role, c)
        pal.setColor(QPalette.Disabled, role, c)
    disabled_fg = QColor("#94a3b8")
    pal.setColor(QPalette.Disabled, QPalette.WindowText, disabled_fg)
    pal.setColor(QPalette.Disabled, QPalette.Text, disabled_fg)
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, disabled_fg)
    return pal


def apply_light_theme(app: QApplication | None = None) -> None:
    """Force Fusion style, explicit light QPalette, and APP_QSS on the QApplication."""
    target = app or QApplication.instance()
    if target is None:
        return
    if isinstance(target, QApplication):
        target.setStyle("Fusion")
        target.setProperty("biostat_base_style", target.style().objectName() or "fusion")
        target.setPalette(build_light_palette())
        target.setStyleSheet(APP_QSS)
