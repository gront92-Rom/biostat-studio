"""Entry point for BioStat Studio desktop application."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtWidgets import QApplication

from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.theme import apply_light_theme


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BioStat Studio offline biostatistics workbench")
    parser.add_argument("--db", default=None, help="Optional path to SQLite workspace database")
    args, qt_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    app = QApplication.instance() or QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("BioStat Studio")
    apply_light_theme(app)
    win = MainWindow(db_path=args.db)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
