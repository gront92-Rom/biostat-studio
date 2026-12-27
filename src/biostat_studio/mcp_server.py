"""Zero-dependency MCP Server for BioStat Studio (stdio JSON-RPC 2.0 + optional Streamable HTTP).

Exposes all 17 verified scientific tools backed strictly by the unified headless
`BioStatService` core — never reimplementing statistics or bypassing scientific guards.

Usage:
    python -m biostat_studio.mcp_server [--db PATH]
    python -m biostat_studio.mcp_server --transport http --host 127.0.0.1 --port 8765 [--db PATH]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from biostat_studio import __version__
from biostat_studio.core.models import (
    ExportBlockedError,
    ImmutableSnapshotError,
    PermissionDeniedError,
    RevisionConflictError,
    ScientificGuardError,
)
from biostat_studio.core.service import BioStatService

MCP_PROTOCOL_VERSION = "2024-11-05"


def _tool_def(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None, *, read_only: bool = False) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": read_only,
            "destructiveHint": False,
            "openWorldHint": False,
        },
    }


TOOLS: list[dict[str, Any]] = [
    _tool_def("list_projects", "List scientific projects with tables, analyses, graphs, and layouts.", {}, read_only=True),
    _tool_def(
        "import_data",
        "Import Excel/CSV/TSV/Prism (.pzfx) file or structured inline rows into a NEW table with an immutable rev-1 raw snapshot.",
        {
            "project_id": {"type": "string"},
            "name": {"type": "string"},
            "file_path": {"type": "string"},
            "columns": {"type": "array", "items": {"type": "object"}},
            "rows": {"type": "array", "items": {"type": "array"}},
            "table_type": {"type": "string", "enum": ["column", "xy", "grouped", "nested", "repeated_measures", "multivariable"]},
            "decimal_separator": {"type": "string", "enum": [".", ","]},
            "notes": {"type": "string"},
        },
    ),
    _tool_def(
        "inspect_dataset",
        "Inspect table schema, column roles, missing counts, sample rows, snapshots, and pseudoreplication structure.",
        {"table_id": {"type": "string"}, "sample_rows": {"type": "integer", "minimum": 0, "maximum": 100}},
        ["table_id"],
        read_only=True,
    ),
    _tool_def(
        "validate_dataset",
        "Validate missing cells, non-numeric tokens, group sizes, pairing, and biological-unit nesting.",
        {"table_id": {"type": "string"}},
        ["table_id"],
        read_only=True,
    ),
    _tool_def(
        "recommend_analysis",
        "Recommend appropriate registered statistical methods and plot types from experimental design (zero p-value peeking).",
        {"table_id": {"type": "string"}},
        ["table_id"],
        read_only=True,
    ),
    _tool_def("list_methods", "List all registered Python/R statistical methods, engines, defaults, runtime availability, and validation cards.", {}, read_only=True),
    _tool_def(
        "run_analysis",
        "Execute a registered verified statistical method via isolated Python or R worker. Enforces nesting & anti-p-hacking guards.",
        {
            "table_id": {"type": "string"},
            "method_id": {"type": "string"},
            "role_mapping": {"type": "object"},
            "engine_id": {"type": "string"},
            "options": {"type": "object"},
            "name": {"type": "string"},
            "analysis_id": {"type": "string"},
        },
        ["table_id", "method_id", "role_mapping"],
    ),
    _tool_def(
        "get_results",
        "Retrieve numerical results, summary tables, provenance, scripts, and Methods text for an analysis.",
        {"analysis_id": {"type": "string"}},
        ["analysis_id"],
        read_only=True,
    ),
    _tool_def(
        "get_diagnostics",
        "Retrieve assumption checks, model convergence, singularity flags, and warnings for an analysis.",
        {"analysis_id": {"type": "string"}},
        ["analysis_id"],
        read_only=True,
    ),
    _tool_def(
        "create_graph",
        "Create a persisted editable GraphSpec (7 core types + 5 S10.6 Cardiac Physiology types).",
        {
            "table_id": {"type": "string"},
            "name": {"type": "string"},
            "graph_type": {
                "type": "string",
                "enum": [
                    "xy", "xy_line", "grouped_scatter", "bar_points", "distribution", "paired", "superplot",
                    "kinetic_trace", "spark_rate", "bland_altman", "poincare", "restitution",
                ],
            },
            "analysis_id": {"type": "string"},
            "options": {"type": "object"},
        },
        ["table_id"],
    ),
    _tool_def(
        "update_graph",
        "Update styling, axes, labels, curve fit, or annotations on an existing GraphSpec (supports optimistic expected_revision).",
        {
            "graph_id": {"type": "string"},
            "name": {"type": "string"},
            "graph_type": {"type": "string"},
            "analysis_id": {"type": "string"},
            "options": {"type": "object"},
            "expected_revision": {"type": "integer"},
            "merge_options": {"type": "boolean"},
        },
        ["graph_id"],
    ),
    _tool_def(
        "add_comparisons",
        "Attach verified comparison brackets from a current analysis run (forbids forged 'verified' brackets) or explicit manual annotations.",
        {
            "graph_id": {"type": "string"},
            "analysis_id": {"type": "string"},
            "significant_only": {"type": "boolean"},
            "manual_annotations": {"type": "array", "items": {"type": "object"}},
            "bracket_format": {"type": "string", "enum": ["stars_p", "stars", "p_value", "compact_p"]},
            "bracket_line_style": {"type": "string", "enum": ["bracket", "line"]},
            "hide_ns": {"type": "boolean"},
            "expected_revision": {"type": "integer"},
        },
        ["graph_id"],
    ),
    _tool_def(
        "create_layout",
        "Create or update a persisted multi-panel publication LayoutSpec (A–D) referencing saved graphs or tables.",
        {
            "name": {"type": "string"},
            "panel_ids": {"type": "array", "items": {"type": "string"}},
            "project_id": {"type": "string"},
            "grid": {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2},
            "options": {"type": "object"},
            "layout_id": {"type": "string"},
            "expected_revision": {"type": "integer"},
        },
        ["name", "panel_ids"],
    ),
    _tool_def(
        "render_preview",
        "Render a graph or multi-panel layout to an in-memory PNG image for visual inspection (supports grayscale/deuteranopia proofing).",
        {
            "graph_id": {"type": "string"},
            "layout_id": {"type": "string"},
            "dpi": {"type": "integer", "minimum": 72, "maximum": 300},
            "proofing": {"type": "string", "enum": ["none", "grayscale", "deuteranopia"]},
        },
        read_only=True,
    ),
    _tool_def(
        "export_figure",
        "Export a validated graph or multi-panel layout to SVG, PDF (TrueType), EPS, TIFF (LZW, default 300 dpi), or PNG (default 600 dpi) with exact-size verification & figure audit. Blocks stale/errored runs.",
        {
            "output_path": {"type": "string"},
            "fmt": {"type": "string", "enum": ["svg", "pdf", "eps", "tiff", "png"]},
            "graph_id": {"type": "string"},
            "layout_id": {"type": "string"},
            "dpi": {"type": "integer", "minimum": 150, "maximum": 1200},
        },
        ["output_path"],
    ),
    _tool_def(
        "audit_analysis",
        "Audit reproducibility, SHA-256 hash parity, immutable snapshot status, engine/package versions, and run history.",
        {"analysis_id": {"type": "string"}},
        ["analysis_id"],
        read_only=True,
    ),
    _tool_def(
        "open_in_gui",
        "Queue navigation so an open BioStat Studio desktop window focuses the requested table, analysis, graph, layout, or Agent Center.",
        {
            "target_type": {"type": "string", "enum": ["table", "analysis", "graph", "layout", "agent_center"]},
            "target_id": {"type": "string"},
        },
        ["target_type"],
    ),
]


class BioStatMCPDispatcher:
    """Pure JSON-RPC 2.0 protocol handler wrapping BioStatService."""

    def __init__(self, service: BioStatService) -> None:
        self.service = service

    def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        s = self.service
        a = dict(args or {})
        try:
            with contextlib.redirect_stdout(sys.stderr):
                if name == "list_projects":
                    res = s.list_projects()
                elif name == "list_methods":
                    res = s.list_methods()
                elif name == "import_data":
                    res = s.import_data(**a)
                elif name == "inspect_dataset":
                    res = s.inspect_dataset(**a)
                elif name == "validate_dataset":
                    res = s.validate_dataset(**a)
                elif name == "recommend_analysis":
                    res = s.recommend_analysis(**a)
                elif name == "run_analysis":
                    res = s.run_analysis(**a)
                elif name == "get_results":
                    res = s.get_results(**a)
                elif name == "get_diagnostics":
                    res = s.get_diagnostics(**a)
                elif name == "create_graph":
                    res = s.create_graph(**a)
                elif name == "update_graph":
                    res = s.update_graph(**a)
                elif name == "add_comparisons":
                    res = s.add_comparisons(**a)
                elif name == "create_layout":
                    res = s.create_layout(**a)
                elif name == "render_preview":
                    res = s.render_preview(**a)
                    b64 = res.pop("png_base64")
                    return {
                        "content": [
                            {"type": "image", "data": b64, "mimeType": "image/png"},
                            {"type": "text", "text": json.dumps(res, ensure_ascii=False, default=str)},
                        ],
                        "isError": res.get("status") == "blocked",
                    }
                elif name == "export_figure":
                    res = s.export_figure(**a)
                elif name == "audit_analysis":
                    res = s.audit_analysis(**a)
                elif name == "open_in_gui":
                    res = s.open_in_gui(**a)
                else:
                    return {
                        "content": [{"type": "text", "text": json.dumps({"status": "error", "error_type": "UnknownTool", "message": f"Unknown tool: {name}"})}],
                        "isError": True,
                    }
            return {
                "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, default=str)}],
                "isError": False,
            }
        except (PermissionDeniedError, ScientificGuardError, RevisionConflictError, ExportBlockedError, ImmutableSnapshotError) as exc:
            return {
                "content": [{"type": "text", "text": json.dumps({"status": "blocked", "error_type": type(exc).__name__, "message": str(exc)}, ensure_ascii=False)}],
                "isError": True,
            }
        except Exception as exc:
            return {
                "content": [{"type": "text", "text": json.dumps({"status": "error", "error_type": type(exc).__name__, "message": str(exc)}, ensure_ascii=False)}],
                "isError": True,
            }

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = str(msg.get("method", ""))
        req_id = msg.get("id")
        params = msg.get("params") or {}

        # Notifications carry no id and expect no response
        if req_id is None:
            return None

        if method == "initialize":
            client_info = params.get("clientInfo") or {}
            if client_info.get("name"):
                self.service.client_name = str(client_info["name"])
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "biostat-studio",
                        "version": __version__,
                    },
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
        if method == "tools/call":
            t_name = str(params.get("name", ""))
            t_args = params.get("arguments") or {}
            return {"jsonrpc": "2.0", "id": req_id, "result": self._call_tool(t_name, t_args)}
        if method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "resources": [
                        {
                            "uri": "biostat://workspace/projects",
                            "name": "BioStat Studio Projects",
                            "mimeType": "application/json",
                        },
                        {
                            "uri": "biostat://registry/methods",
                            "name": "Registered Statistical Methods",
                            "mimeType": "application/json",
                        },
                    ]
                },
            }
        if method == "resources/read":
            uri = str(params.get("uri", ""))
            if uri == "biostat://workspace/projects":
                payload = self.service.list_projects()
            elif uri == "biostat://registry/methods":
                payload = self.service.list_methods()
            else:
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": f"Unknown resource: {uri}"}}
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(payload, ensure_ascii=False, default=str)}]
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def _run_stdio_server(service: BioStatService) -> int:
    dispatcher = BioStatMCPDispatcher(service)
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer

    while True:
        first_line = stdin.readline()
        if not first_line:
            break
        stripped = first_line.strip()
        if not stripped:
            continue

        use_content_length = False
        if stripped.lower().startswith(b"content-length:"):
            use_content_length = True
            content_len = int(stripped.split(b":", 1)[1].strip())
            # Read remaining headers until blank line
            while True:
                hdr = stdin.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            raw_body = stdin.read(content_len)
        else:
            raw_body = stripped

        try:
            msg = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            enc = (json.dumps(err, ensure_ascii=False) + "\n").encode("utf-8")
            stdout.write(enc)
            stdout.flush()
            continue

        resp = dispatcher.handle_message(msg)
        if resp is None:
            continue
        body = json.dumps(resp, ensure_ascii=False, default=str).encode("utf-8")
        if use_content_length:
            frame = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
            stdout.write(frame)
        else:
            stdout.write(body + b"\n")
        stdout.flush()
    return 0


def _run_http_server(db_path: str | None, host: str, port: int, client_name: str) -> int:
    class MCPHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                payload = json.dumps({"status": "ok", "server": "biostat-studio", "version": __version__}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if self.path not in ("/mcp", "/"):
                self.send_response(404)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length)
            try:
                msg = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                err = json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err)))
                self.end_headers()
                self.wfile.write(err)
                return

            with BioStatService(db_path, default_actor="mcp", client_name=client_name or "http_client") as svc:
                resp = BioStatMCPDispatcher(svc).handle_message(msg)
            if resp is None:
                self.send_response(202)
                self.end_headers()
                return
            out = json.dumps(resp, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = ThreadingHTTPServer((host, int(port)), MCPHandler)
    sys.stderr.write(f"BioStat MCP HTTP server listening on http://{host}:{port}/mcp\n")
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="biostat-mcp", description="BioStat Studio MCP Server")
    parser.add_argument("--db", default=None, help="Path to SQLite workspace database")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--client", default="mcp_client", help="Default client label recorded in audit log")
    args = parser.parse_args(argv)

    if args.transport == "http":
        return _run_http_server(args.db, args.host, args.port, args.client)
    with BioStatService(args.db, default_actor="mcp", client_name=args.client) as svc:
        return _run_stdio_server(svc)


if __name__ == "__main__":
    raise SystemExit(main())
