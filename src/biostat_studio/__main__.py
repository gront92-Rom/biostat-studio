"""Entry point for BioStat Studio desktop application."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtWidgets import QApplication

from biostat_studio.ui.main_window import MainWindow
from biostat_studio.ui.theme import apply_light_theme


def _run_smoke_test() -> int:
    """Headless self-check verifying GUI, frozen Python worker, clipboard, and bundle data files."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from biostat_studio.core.config import get_r_scripts_dir
    from biostat_studio.core.models import ColumnMeta, ColumnRole, TableType
    from biostat_studio.core.provenance import build_standalone_python_worker_source

    app = QApplication.instance() or QApplication([sys.argv[0]])
    apply_light_theme(app)
    with tempfile.TemporaryDirectory(prefix="biostat_smoke_") as td:
        db_path = Path(td) / "smoke.sqlite"
        win = MainWindow(db_path=db_path)
        try:
            cols = [ColumnMeta("Group", ColumnRole.GROUP), ColumnMeta("Value", ColumnRole.VALUE)]
            rows = [["Ctrl", 10.0], ["Ctrl", 11.0], ["Ctrl", 9.5], ["Drug", 15.0], ["Drug", 16.0], ["Drug", 14.5]]
            tbl = win.db.create_table(win.project_id, "Smoke", TableType.COLUMN, cols, rows)
            res = win.service.run_analysis(
                tbl.table_id,
                "ttest_independent",
                {"value_col": "Value", "group_col": "Group"},
                engine_id="python_scipy",
            )
            assert res["status"] == "ok", f"Smoke analysis failed: {res}"
            win._load_table(tbl.table_id)
            win._create_graph_from_active()
            assert win.graph_view.copy_to_clipboard(dpi=150, silent=True) is True
            worker_src = build_standalone_python_worker_source()
            assert "execute_analysis" in worker_src
            assert (get_r_scripts_dir() / "runner.R").is_file()
        finally:
            win.close()
    print("SMOKE_TEST_OK", flush=True)
    os._exit(0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BioStat Studio offline biostatistics workbench")
    parser.add_argument("--db", default=None, help="Optional path to SQLite workspace database")
    parser.add_argument("--open", dest="open_target", default=None, help="Optional initial target kind:id (e.g. graph:grp_123 or agent_center)")
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    args, qt_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    if args.smoke_test:
        return _run_smoke_test()

    app = QApplication.instance() or QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("BioStat Studio")
    apply_light_theme(app)
    win = MainWindow(db_path=args.db)
    win.show()
    if args.open_target:
        if ":" in args.open_target:
            kind, obj_id = args.open_target.split(":", 1)
            win.navigate_to_target(kind, obj_id)
        else:
            win.navigate_to_target(args.open_target, "")
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
