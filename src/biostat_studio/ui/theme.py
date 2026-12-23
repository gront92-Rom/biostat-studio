"""Original clean scientific light theme (QSS) for BioStat Studio."""

from __future__ import annotations

APP_QSS = """
QMainWindow, QDialog {
    background-color: #f4f6f9;
    color: #16202a;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}

QToolBar {
    background-color: #ffffff;
    border-bottom: 1px solid #d8dee6;
    spacing: 5px;
    padding: 5px 8px;
}

QToolBar QToolButton {
    background-color: #f8fafc;
    color: #1e293b;
    border: 1px solid #d8dee6;
    border-radius: 6px;
    padding: 5px 10px;
    font-weight: 500;
}

QToolBar QToolButton:hover {
    background-color: #ebf2f7;
    border-color: #9cb2c9;
}

QToolBar QToolButton:pressed {
    background-color: #dce8f2;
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

QTreeWidget {
    background-color: #ffffff;
    border: 1px solid #d8dee6;
    border-radius: 8px;
    padding: 4px;
    outline: none;
}

QTreeWidget::item {
    padding: 5px 6px;
    border-radius: 4px;
}

QTreeWidget::item:selected {
    background-color: #e4f0ed;
    color: #104238;
    font-weight: 600;
}

QTreeWidget::item:hover:!selected {
    background-color: #f1f5f9;
}

QTableView {
    background-color: #ffffff;
    alternate-background-color: #f9fbfd;
    gridline-color: #e2e8f0;
    border: 1px solid #d8dee6;
    border-radius: 6px;
    selection-background-color: #d7ebe6;
    selection-color: #0f2e28;
    font-family: "Segoe UI", "Consolas", sans-serif;
    font-size: 13px;
}

QHeaderView::section {
    background-color: #eef2f6;
    color: #243447;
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
}

QComboBox, QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 5px 8px;
    color: #16202a;
}

QGroupBox {
    background-color: #ffffff;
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
