"""Entry point for BioStat Studio desktop application."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from biostat_studio.ui.main_window import MainWindow


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("BioStat Studio")
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
