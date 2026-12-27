"""Machine-readable CLI for BioStat Studio (uses unified headless BioStatService).

Usage:
    python -m biostat_studio.cli [--db PATH] [--pretty] <command> ...
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import Any

from biostat_studio.core.models import (
    ExportBlockedError,
    ImmutableSnapshotError,
    PermissionDeniedError,
    RevisionConflictError,
    ScientificGuardError,
)
from biostat_studio.core.service import BioStatService


def _parse_json_arg(raw: str | None, default: Any) -> Any:
    if raw is None or not str(raw).strip():
        return default
    return json.loads(raw)


def _emit_json(payload: Any, *, pretty: bool = False) -> None:
    txt = json.dumps(payload, ensure_ascii=False, indent=2 if pretty else None, default=str)
    sys.stdout.buffer.write((txt + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="biostat-cli", description="BioStat Studio headless scientific CLI (JSON output)")
    p.add_argument("--db", default=None, help="Path to SQLite workspace database")
    p.add_argument("--pretty", action="store_true", help="Pretty-print JSON output")
    p.add_argument("--client", default="cli", help="Client identifier recorded in audit log")

    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("projects", help="List projects, tables, analyses, graphs, and layouts")
    sub.add_parser("methods", help="List registered statistical methods, engines, and validation cards")

    imp = sub.add_parser("import", help="Import CSV/TSV/XLSX/PZFX into a new table")
    imp.add_argument("file", help="Path to data file")
    imp.add_argument("--project", default=None)
    imp.add_argument("--name", default=None)
    imp.add_argument("--type", dest="table_type", default=None)
    imp.add_argument("--decimal", default=".")

    ins = sub.add_parser("inspect", help="Inspect table structure and pseudoreplication")
    ins.add_argument("table_id")
    ins.add_argument("--sample-rows", type=int, default=8)

    val = sub.add_parser("validate", help="Validate missing values, groups, pairing, and nesting")
    val.add_argument("table_id")

    rec = sub.add_parser("recommend", help="Design-based method recommendation (zero p-value peeking)")
    rec.add_argument("table_id")

    run = sub.add_parser("run", help="Run a verified Python or R analysis")
    run.add_argument("--table", required=True)
    run.add_argument("--method", required=True)
    run.add_argument("--roles", required=True, help="JSON dict of role_mapping")
    run.add_argument("--engine", default=None)
    run.add_argument("--options", default=None, help="JSON dict of method options")
    run.add_argument("--name", default=None)
    run.add_argument("--analysis-id", default="")

    res = sub.add_parser("results", help="Fetch latest numerical results for an analysis")
    res.add_argument("analysis_id")

    diag = sub.add_parser("diagnostics", help="Fetch assumptions, warnings, and convergence checks")
    diag.add_argument("analysis_id")

    gc = sub.add_parser("graph-create", help="Create a GraphSpec")
    gc.add_argument("--table", required=True)
    gc.add_argument("--name", default=None)
    gc.add_argument("--type", dest="graph_type", default=None)
    gc.add_argument("--analysis", default=None)
    gc.add_argument("--options", default=None, help="JSON dict of GraphSpec options")

    gu = sub.add_parser("graph-update", help="Update a GraphSpec (with optional optimistic revision lock)")
    gu.add_argument("graph_id")
    gu.add_argument("--name", default=None)
    gu.add_argument("--type", dest="graph_type", default=None)
    gu.add_argument("--analysis", default=None)
    gu.add_argument("--options", default=None, help="JSON dict of GraphSpec options")
    gu.add_argument("--expected-revision", type=int, default=None)
    gu.add_argument("--replace-options", action="store_true")

    ac = sub.add_parser("add-comparisons", help="Attach verified or explicit manual comparison brackets")
    ac.add_argument("graph_id")
    ac.add_argument("--analysis", default=None)
    ac.add_argument("--significant-only", action="store_true")
    ac.add_argument("--manual", default=None, help="JSON list of manual comparison annotation dicts")
    ac.add_argument("--format", dest="bracket_format", default=None)
    ac.add_argument("--style", dest="bracket_line_style", default=None)
    ac.add_argument("--hide-ns", action="store_true")
    ac.add_argument("--expected-revision", type=int, default=None)

    lc = sub.add_parser("layout-create", help="Create or update a multi-panel LayoutSpec")
    lc.add_argument("--name", required=True)
    lc.add_argument("--panels", required=True, help="JSON list of panel IDs (e.g. ['graph:grp_1', 'tbl_2'])")
    lc.add_argument("--grid", default="2x2", help="Grid shape: 2x2, 1x2, 2x1, 1x3, 3x1, 2x3, or 3x2")
    lc.add_argument("--options", default=None, help="JSON dict of LayoutSpec options (template, style_preset, panel_case, hide_panel_titles)")
    lc.add_argument("--project", default=None)
    lc.add_argument("--layout-id", default="")
    lc.add_argument("--expected-revision", type=int, default=None)

    prv = sub.add_parser("preview", help="Render PNG preview (saves to --out or prints base64 JSON)")
    prv_grp = prv.add_mutually_exclusive_group(required=True)
    prv_grp.add_argument("--graph", dest="graph_id")
    prv_grp.add_argument("--layout", dest="layout_id")
    prv.add_argument("--dpi", type=int, default=160)
    prv.add_argument("--proofing", default="none")
    prv.add_argument("--out", default=None, help="Optional PNG output file path")

    exp = sub.add_parser("export", help="Export verified graph or layout to SVG/PDF/EPS/PNG/TIFF")
    exp_grp = exp.add_mutually_exclusive_group(required=True)
    exp_grp.add_argument("--graph", dest="graph_id")
    exp_grp.add_argument("--layout", dest="layout_id")
    exp.add_argument("--out", required=True)
    exp.add_argument("--format", dest="fmt", default="pdf")
    exp.add_argument("--dpi", type=int, default=None, help="Optional raster DPI override (300/450/600/1200)")

    sub.add_parser("presets", help="List S10.1 Scientific Style Engine presets")

    af = sub.add_parser("audit-figure", help="Run S10.3 Scientific Figure Audit on a graph or layout")
    af_grp = af.add_mutually_exclusive_group(required=True)
    af_grp.add_argument("--graph", dest="graph_id")
    af_grp.add_argument("--layout", dest="layout_id")

    aud = sub.add_parser("audit", help="Audit analysis reproducibility and provenance")
    aud.add_argument("analysis_id")

    opn = sub.add_parser("open-gui", help="Queue open/focus target in running BioStat Studio GUI")
    opn.add_argument("target_type", choices=["table", "analysis", "graph", "layout", "agent_center"])
    opn.add_argument("target_id", nargs="?", default="")

    sub.add_parser("permissions", help="Show current agent permissions")

    alog = sub.add_parser("audit-log", help="List recent agent/CLI/MCP activity log entries")
    alog.add_argument("--limit", type=int, default=50)
    alog.add_argument("--actor", default="all")
    alog.add_argument("--status", default="all")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        with BioStatService(args.db, default_actor="cli", client_name=args.client) as svc:
            cmd = args.command
            if cmd == "projects":
                out = svc.list_projects()
            elif cmd == "methods":
                out = svc.list_methods()
            elif cmd == "import":
                out = svc.import_data(
                    project_id=args.project,
                    name=args.name,
                    file_path=args.file,
                    table_type=args.table_type,
                    decimal_separator=args.decimal,
                )
            elif cmd == "inspect":
                out = svc.inspect_dataset(args.table_id, sample_rows=args.sample_rows)
            elif cmd == "validate":
                out = svc.validate_dataset(args.table_id)
            elif cmd == "recommend":
                out = svc.recommend_analysis(args.table_id)
            elif cmd == "run":
                out = svc.run_analysis(
                    args.table,
                    args.method,
                    _parse_json_arg(args.roles, {}),
                    engine_id=args.engine,
                    options=_parse_json_arg(args.options, {}),
                    name=args.name,
                    analysis_id=args.analysis_id,
                )
            elif cmd == "results":
                out = svc.get_results(args.analysis_id)
            elif cmd == "diagnostics":
                out = svc.get_diagnostics(args.analysis_id)
            elif cmd == "graph-create":
                out = svc.create_graph(
                    args.table,
                    name=args.name,
                    graph_type=args.graph_type,
                    analysis_id=args.analysis,
                    options=_parse_json_arg(args.options, {}),
                )
            elif cmd == "graph-update":
                out = svc.update_graph(
                    args.graph_id,
                    name=args.name,
                    graph_type=args.graph_type,
                    analysis_id=args.analysis,
                    options=_parse_json_arg(args.options, None),
                    expected_revision=args.expected_revision,
                    merge_options=not args.replace_options,
                )
            elif cmd == "add-comparisons":
                out = svc.add_comparisons(
                    args.graph_id,
                    analysis_id=args.analysis,
                    significant_only=args.significant_only,
                    manual_annotations=_parse_json_arg(args.manual, None),
                    bracket_format=args.bracket_format,
                    bracket_line_style=args.bracket_line_style,
                    hide_ns=True if args.hide_ns else None,
                    expected_revision=args.expected_revision,
                )
            elif cmd == "layout-create":
                gr, gc = [int(x) for x in args.grid.lower().split("x", 1)]
                out = svc.create_layout(
                    args.name,
                    _parse_json_arg(args.panels, []),
                    project_id=args.project,
                    grid=(gr, gc),
                    options=_parse_json_arg(args.options, {}),
                    layout_id=args.layout_id,
                    expected_revision=args.expected_revision,
                )
            elif cmd == "preview":
                out = svc.render_preview(
                    graph_id=args.graph_id,
                    layout_id=args.layout_id,
                    dpi=args.dpi,
                    proofing=args.proofing,
                )
                if args.out:
                    target = Path(args.out)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(base64.b64decode(out.pop("png_base64")))
                    out["output_path"] = str(target.resolve())
            elif cmd == "export":
                out = svc.export_figure(
                    args.out,
                    args.fmt,
                    graph_id=args.graph_id,
                    layout_id=args.layout_id,
                    dpi=args.dpi,
                )
            elif cmd == "presets":
                out = svc.list_presets()
            elif cmd == "audit-figure":
                out = svc.audit_figure(graph_id=args.graph_id, layout_id=args.layout_id)
            elif cmd == "audit":
                out = svc.audit_analysis(args.analysis_id)
            elif cmd == "open-gui":
                out = svc.open_in_gui(args.target_type, args.target_id)
            elif cmd == "permissions":
                out = svc.db.get_agent_permissions().to_dict()
            elif cmd == "audit-log":
                out = {"events": svc.db.list_audit_logs(limit=args.limit, actor_filter=args.actor, status_filter=args.status)}
            else:
                raise ValueError(f"Unknown command: {cmd}")
        _emit_json(out, pretty=args.pretty)
        return 0
    except (PermissionDeniedError, ScientificGuardError, RevisionConflictError, ExportBlockedError, ImmutableSnapshotError) as exc:
        _emit_json({"status": "blocked", "error_type": type(exc).__name__, "message": str(exc)}, pretty=args.pretty)
        return 2
    except Exception as exc:
        _emit_json({"status": "error", "error_type": type(exc).__name__, "message": str(exc)}, pretty=args.pretty)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
