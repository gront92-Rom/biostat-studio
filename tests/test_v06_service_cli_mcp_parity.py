"""BioStat Studio v0.6 verification: S10 Service/CLI/MCP parity, S11 sync, S12 Agent Center, and Section 10 guards.

All tests run exclusively against isolated `tmp_path` SQLite databases and NEVER touch
the user workspace at `~/.biostat_studio/biostat_workspace.sqlite`.
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import math
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from biostat_studio.api import (
    BioStatService,
    ExportBlockedError,
    PermissionDeniedError,
    RevisionConflictError,
    ScientificGuardError,
)
from biostat_studio.core.config import detect_runtime
from biostat_studio.core.database import BioStatDatabase
from biostat_studio.core.models import (
    AgentPermissions,
    AnalysisSpec,
    ColumnMeta,
    ColumnRole,
    TableType,
)
from biostat_studio.mcp_server import TOOLS
from biostat_studio.ui.main_window import MainWindow

EXPECTED_MCP_TOOLS = {
    "list_projects",
    "import_data",
    "inspect_dataset",
    "validate_dataset",
    "recommend_analysis",
    "list_methods",
    "run_analysis",
    "get_results",
    "get_diagnostics",
    "create_graph",
    "update_graph",
    "add_comparisons",
    "create_layout",
    "render_preview",
    "export_figure",
    "audit_analysis",
    "open_in_gui",
}


def _qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _run_cli(db_path: Path, *args: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [sys.executable, "-m", "biostat_studio.cli", "--db", str(db_path), "--client", "pytest_cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.stdout.strip(), f"CLI produced empty stdout (rc={proc.returncode}, stderr={proc.stderr})"
    return proc.returncode, json.loads(proc.stdout)


class _MCPStdioClient:
    """Minimal pure-stdlib MCP stdio client supporting newline-delimited or Content-Length framing."""

    def __init__(self, db_path: Path, *, use_content_length: bool = False) -> None:
        self.use_content_length = use_content_length
        self.next_id = 1
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "biostat_studio.mcp_server", "--db", str(db_path), "--client", "pytest_mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        req_id = self.next_id
        self.next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self.use_content_length:
            self.proc.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
        else:
            self.proc.stdin.write(body + b"\n")
        self.proc.stdin.flush()

        first = self.proc.stdout.readline()
        assert first, f"MCP server closed stdout unexpectedly; stderr={self._stderr_tail()}"
        if first.strip().lower().startswith(b"content-length:"):
            length = int(first.split(b":", 1)[1].strip())
            while True:
                hdr = self.proc.stdout.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            raw = self.proc.stdout.read(length)
        else:
            raw = first
        return json.loads(raw.decode("utf-8"))

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        assert self.proc.stdin is not None
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if self.use_content_length:
            self.proc.stdin.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
        else:
            self.proc.stdin.write(body + b"\n")
        self.proc.stdin.flush()

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, list[dict[str, Any]]]:
        resp = self.send("tools/call", {"name": name, "arguments": arguments or {}})
        assert "result" in resp, f"MCP JSON-RPC error for {name}: {resp}"
        res = resp["result"]
        return bool(res.get("isError")), list(res.get("content") or [])

    def call_tool_json(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any]]:
        is_err, content = self.call_tool(name, arguments)
        txt = next(item["text"] for item in content if item["type"] == "text")
        return is_err, json.loads(txt)

    def _stderr_tail(self) -> str:
        if self.proc.stderr is None:
            return ""
        try:
            return self.proc.stderr.read().decode("utf-8", errors="replace")[-1000:]
        except Exception:
            return ""

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)

    def __enter__(self) -> _MCPStdioClient:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


def _seed_independent_anova_table(db: BioStatDatabase, pid: str) -> str:
    cols = [
        ColumnMeta("Group", role=ColumnRole.GROUP),
        ColumnMeta("Tau_ms", role=ColumnRole.VALUE),
    ]
    rows = [
        ["Ctrl", 120.0], ["Ctrl", 124.0], ["Ctrl", 118.0], ["Ctrl", 122.0],
        ["DrugA", 98.0], ["DrugA", 95.0], ["DrugA", 101.0], ["DrugA", 96.0],
        ["DrugB", 82.0], ["DrugB", 85.0], ["DrugB", 80.0], ["DrugB", 84.0],
    ]
    tbl = db.create_table(pid, "Independent ANOVA", TableType.COLUMN, cols, rows)
    return tbl.table_id


def _seed_dose_response_table(db: BioStatDatabase, pid: str) -> str:
    cols = [
        ColumnMeta("Dose_nM", role=ColumnRole.TIME_OR_DOSE),
        ColumnMeta("Response_pct", role=ColumnRole.VALUE),
    ]
    # Exact-ish 4PL curve: Bottom=5, Top=95, EC50=10 nM, Hill=1.2
    rows: list[list[float]] = []
    for d in (0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0, 1000.0):
        base = 5.0 + 90.0 / (1.0 + (10.0 / d) ** 1.2)
        rows.append([d, round(base - 1.2, 3)])
        rows.append([d, round(base + 1.1, 3)])
    tbl = db.create_table(pid, "Dose Response LL4", TableType.XY, cols, rows)
    return tbl.table_id


def _nested_ca_columns_and_rows() -> tuple[list[dict[str, Any]], list[list[Any]]]:
    cols = [
        ColumnMeta("Animal", role=ColumnRole.SUBJECT, unit_level="biological_unit").to_dict(),
        ColumnMeta("Cell", role=ColumnRole.SUBUNIT, unit_level="technical_replicate").to_dict(),
        ColumnMeta("Genotype", role=ColumnRole.GROUP).to_dict(),
        ColumnMeta("Treatment", role=ColumnRole.FACTOR).to_dict(),
        ColumnMeta("Peak_dF_F0", role=ColumnRole.VALUE).to_dict(),
    ]
    rows: list[list[Any]] = []
    animals = [
        ("WT_1", "WT", 0.0), ("WT_2", "WT", 0.15), ("WT_3", "WT", -0.10), ("WT_4", "WT", 0.05),
        ("KO_1", "Cav3-KO", -0.05), ("KO_2", "Cav3-KO", 0.12), ("KO_3", "Cav3-KO", -0.14), ("KO_4", "Cav3-KO", 0.08),
    ]
    for anim, geno, shift in animals:
        for idx, off in enumerate((-0.08, 0.0, 0.07), start=1):
            base_val = 2.40 if geno == "WT" else 1.85
            ex_val = 3.10 if geno == "WT" else 2.05
            rows.append([anim, f"{anim}_c{idx}b", geno, "Baseline", round(base_val + shift + off, 4)])
            rows.append([anim, f"{anim}_c{idx}e", geno, "Exendin-4", round(ex_val + shift + off, 4)])
    return cols, rows


def _extract_first_posthoc_p(res_dict: dict[str, Any]) -> float:
    for tbl in res_dict.get("summary_tables", []):
        name_l = str(tbl.get("title", "") or tbl.get("name", "")).lower()
        if "post" in name_l or "tukey" in name_l or "pair" in name_l or "emmeans" in name_l or "contrast" in name_l:
            rows = tbl.get("rows", [])
            for r in rows:
                if isinstance(r, dict):
                    for key in ("p-adj", "p_adj", "p_value", "p.value", "p"):
                        val = r.get(key)
                        if isinstance(val, (int, float)):
                            return float(val)
                else:
                    cols = [c.lower() for c in tbl.get("columns", [])]
                    for i, cn in enumerate(cols):
                        if ("p" in cn and "adj" in cn) or cn in ("p_value", "p.value", "p"):
                            val = r[i]
                            if isinstance(val, (int, float)):
                                return float(val)
    raise AssertionError(f"Could not find post-hoc p-value in summary_tables: {res_dict.get('summary_tables')}")


def _assert_metric_close(a: Any, b: Any, *, label: str, rel_tol: float = 1e-12) -> None:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        assert math.isclose(float(a), float(b), rel_tol=rel_tol, abs_tol=1e-12), f"Parity mismatch for {label}: {a} vs {b}"


# ── 1. MCP Protocol, Tool Inventory & HTTP Transport ──────────────────────────

@pytest.mark.parametrize("use_cl", [False, True])
def test_mcp_protocol_tools_and_framing(tmp_path: Path, use_cl: bool) -> None:
    db_path = tmp_path / f"proto_{int(use_cl)}.sqlite"
    with BioStatService(db_path, seed_if_empty=True):
        pass

    assert len(TOOLS) == 17
    assert {t["name"] for t in TOOLS} == EXPECTED_MCP_TOOLS

    with _MCPStdioClient(db_path, use_content_length=use_cl) as mcp:
        init = mcp.send("initialize", {"protocolVersion": "2024-11-05", "clientInfo": {"name": "pytest"}})
        assert init["result"]["serverInfo"]["name"] == "biostat-studio"
        mcp.notify("notifications/initialized")
        assert mcp.send("ping")["result"] == {}

        tlist = mcp.send("tools/list")["result"]["tools"]
        assert len(tlist) == 17
        assert {t["name"] for t in tlist} == EXPECTED_MCP_TOOLS

        rlist = mcp.send("resources/list")["result"]["resources"]
        uris = {r["uri"] for r in rlist}
        assert "biostat://workspace/projects" in uris
        assert "biostat://registry/methods" in uris

        rread = mcp.send("resources/read", {"uri": "biostat://registry/methods"})
        methods_json = json.loads(rread["result"]["contents"][0]["text"])
        assert any(m["method_id"] == "mixed_effects" for m in methods_json["methods"])


def test_mcp_http_transport_smoke(tmp_path: Path) -> None:
    db_path = tmp_path / "http.sqlite"
    with BioStatService(db_path, seed_if_empty=True):
        pass

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    proc = subprocess.Popen(
        [sys.executable, "-m", "biostat_studio.mcp_server", "--db", str(db_path), "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        health = None
        last_err: Exception | None = None
        for _ in range(150):
            if proc.poll() is not None:
                break
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    conn.request("GET", "/health")
                    resp = conn.getresponse()
                    raw = resp.read()
                    if resp.status == 200:
                        health = json.loads(raw.decode("utf-8"))
                        break
                    last_err = RuntimeError(f"HTTP {resp.status}: {raw.decode('utf-8', errors='replace')}")
                finally:
                    conn.close()
            except Exception as exc:
                last_err = exc
                time.sleep(0.1)
        stderr_txt = ""
        if health is None and proc.stderr is not None and proc.poll() is not None:
            stderr_txt = proc.stderr.read().decode("utf-8", errors="replace")
        assert health is not None and health["status"] == "ok", f"HTTP server /health failed (poll={proc.poll()}, err={last_err}, stderr={stderr_txt})"

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(
                "POST",
                "/mcp",
                body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()
        assert {t["name"] for t in payload["result"]["tools"]} == EXPECTED_MCP_TOOLS
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


# ── 2. S10.6 Numerical Parity across GUI / Python API / CLI / MCP ─────────────

def test_s10_6_parity_anova_and_dose_response(tmp_path: Path) -> None:
    _qapp()
    db_path = tmp_path / "parity.sqlite"
    with BioStatDatabase(db_path) as db:
        pid = db.create_project("Parity Project", "")
        anova_tid = _seed_independent_anova_table(db, pid)
        dr_tid = _seed_dose_response_table(db, pid)

    # (a) GUI MainWindow execution
    win = MainWindow(db_path=db_path)
    try:
        anova_spec = win.db.save_analysis_spec(
            AnalysisSpec("", win.project_id, anova_tid, "GUI ANOVA", "one_way_anova", "python_statsmodels", {"value_col": "Tau_ms", "group_col": "Group"}, {"p_adjust": "tukey", "ss_type": 3})
        )
        win._execute_and_show(anova_spec)
        gui_anova = win.db.get_latest_run(anova_spec.analysis_id).to_dict()

        dr_spec = win.db.save_analysis_spec(
            AnalysisSpec("", win.project_id, dr_tid, "GUI LL4", "dose_response", "python_scipy", {"x_col": "Dose_nM", "y_col": "Value"}, {"drc_model": "LL.4"})
        )
        win._execute_and_show(dr_spec)
        gui_dr = win.db.get_latest_run(dr_spec.analysis_id).to_dict()
    finally:
        win.close()

    # (b) Python API execution
    with BioStatService(db_path, default_actor="python_api") as svc:
        api_anova = svc.run_analysis(
            anova_tid,
            "one_way_anova",
            {"value_col": "Tau_ms", "group_col": "Group"},
            engine_id="python_statsmodels",
            options={"p_adjust": "tukey", "ss_type": 3},
        )
        api_dr = svc.run_analysis(
            dr_tid,
            "dose_response",
            {"x_col": "Dose_nM", "y_col": "Value"},
            engine_id="python_scipy",
            options={"drc_model": "LL.4"},
        )

    # (c) CLI subprocess execution
    rc1, cli_anova = _run_cli(
        db_path,
        "run", "--table", anova_tid, "--method", "one_way_anova", "--engine", "python_statsmodels",
        "--roles", json.dumps({"value_col": "Tau_ms", "group_col": "Group"}),
        "--options", json.dumps({"p_adjust": "tukey", "ss_type": 3}),
    )
    assert rc1 == 0
    rc2, cli_dr = _run_cli(
        db_path,
        "run", "--table", dr_tid, "--method", "dose_response", "--engine", "python_scipy",
        "--roles", json.dumps({"x_col": "Dose_nM", "y_col": "Value"}),
        "--options", json.dumps({"drc_model": "LL.4"}),
    )
    assert rc2 == 0

    # (d) MCP stdio subprocess execution (use fresh copy so p-hacking distinct count isn't affected — same method anyway)
    with _MCPStdioClient(db_path) as mcp:
        err1, mcp_anova = mcp.call_tool_json("run_analysis", {
            "table_id": anova_tid,
            "method_id": "one_way_anova",
            "engine_id": "python_statsmodels",
            "role_mapping": {"value_col": "Tau_ms", "group_col": "Group"},
            "options": {"p_adjust": "tukey", "ss_type": 3},
        })
        assert not err1
        err2, mcp_dr = mcp.call_tool_json("run_analysis", {
            "table_id": dr_tid,
            "method_id": "dose_response",
            "engine_id": "python_scipy",
            "role_mapping": {"x_col": "Dose_nM", "y_col": "Value"},
            "options": {"drc_model": "LL.4"},
        })
        assert not err2

    # Assert exact numerical parity (rel_tol=1e-12) across all 4 interfaces
    for label, other in (("API", api_anova), ("CLI", cli_anova), ("MCP", mcp_anova)):
        assert other["status"] == "ok" and gui_anova["status"] == "ok"
        assert other["input_sha256"] == gui_anova["input_sha256"], f"{label} input_sha256 mismatch"
        for k in ("F", "f_statistic", "p_value", "df_between", "df_within"):
            if k in gui_anova["metrics"] and k in other["metrics"]:
                _assert_metric_close(gui_anova["metrics"][k], other["metrics"][k], label=f"ANOVA {label}.{k}")
        _assert_metric_close(_extract_first_posthoc_p(gui_anova), _extract_first_posthoc_p(other), label=f"ANOVA {label}.posthoc_p")

    for label, other in (("API", api_dr), ("CLI", cli_dr), ("MCP", mcp_dr)):
        assert other["status"] == "ok" and gui_dr["status"] == "ok"
        assert other["input_sha256"] == gui_dr["input_sha256"], f"{label} DR sha mismatch"
        for k, gv in gui_dr["metrics"].items():
            if k in other["metrics"] and isinstance(gv, (int, float)):
                _assert_metric_close(gv, other["metrics"][k], label=f"DR {label}.{k}")


def test_s10_6_parity_r_mixed_effects(tmp_path: Path) -> None:
    rt = detect_runtime()
    if not rt.rscript_exe:
        pytest.skip("Rscript not available")
    _qapp()
    db_path = tmp_path / "parity_r.sqlite"
    cols, rows = _nested_ca_columns_and_rows()
    with BioStatService(db_path, default_actor="python_api") as svc:
        imp = svc.import_data(name="CaNested", columns=cols, rows=rows, table_type="nested")
        tid = imp["table_id"]
        pid = imp["project_id"]

    roles = {"value_col": "Peak_dF_F0", "group_col": "Genotype", "subject_col": "Animal", "factor_b_col": "Treatment"}
    opts = {"ddf_method": "Satterthwaite", "p_adjust": "holm"}

    win = MainWindow(db_path=db_path)
    try:
        spec = win.db.save_analysis_spec(AnalysisSpec("", pid, tid, "GUI LMM", "mixed_effects", "r_lme4", roles, opts))
        win._execute_and_show(spec)
        gui_res = win.db.get_latest_run(spec.analysis_id).to_dict()
    finally:
        win.close()

    with BioStatService(db_path, default_actor="python_api") as svc:
        api_res = svc.run_analysis(tid, "mixed_effects", roles, engine_id="r_lme4", options=opts)
    rc, cli_res = _run_cli(db_path, "run", "--table", tid, "--method", "mixed_effects", "--engine", "r_lme4", "--roles", json.dumps(roles), "--options", json.dumps(opts))
    assert rc == 0
    with _MCPStdioClient(db_path) as mcp:
        err, mcp_res = mcp.call_tool_json("run_analysis", {"table_id": tid, "method_id": "mixed_effects", "engine_id": "r_lme4", "role_mapping": roles, "options": opts})
        assert not err

    if gui_res["status"] != "ok":
        pytest.skip(f"R lme4 runtime returned {gui_res['status']}: {gui_res.get('error_message')}")

    for label, other in (("API", api_res), ("CLI", cli_res), ("MCP", mcp_res)):
        assert other["status"] == "ok"
        assert other["input_sha256"] == gui_res["input_sha256"]
        for k, gv in gui_res["metrics"].items():
            if k in other["metrics"] and isinstance(gv, (int, float)):
                _assert_metric_close(gv, other["metrics"][k], label=f"LMM {label}.{k}")


# ── 3. End-to-End Biomedical MCP Workflow ─────────────────────────────────────

def test_mcp_end_to_end_superplot_workflow(tmp_path: Path) -> None:
    db_path = tmp_path / "e2e_mcp.sqlite"
    cols, rows = _nested_ca_columns_and_rows()

    with _MCPStdioClient(db_path) as mcp:
        mcp.send("initialize", {"clientInfo": {"name": "antigravity_test"}})
        err, imp = mcp.call_tool_json("import_data", {"name": "WT_vs_Cav3KO", "columns": cols, "rows": rows, "table_type": "nested"})
        assert not err
        tid = imp["table_id"]

        err, insp = mcp.call_tool_json("inspect_dataset", {"table_id": tid, "sample_rows": 5})
        assert not err and insp["pseudoreplication"]["is_detected"] is True
        assert insp["pseudoreplication"]["n_units"] == 8

        err, val = mcp.call_tool_json("validate_dataset", {"table_id": tid})
        assert not err and val["is_valid"] is True and val["is_nested"] is True

        err, rec = mcp.call_tool_json("recommend_analysis", {"table_id": tid})
        assert not err and rec["recommendations"][0]["method_id"] == "mixed_effects"

        engine = rec["recommendations"][0]["engine_id"]
        err, run = mcp.call_tool_json("run_analysis", {
            "table_id": tid,
            "method_id": "mixed_effects",
            "engine_id": engine,
            "role_mapping": rec["recommendations"][0]["role_mapping"],
        })
        assert not err, run
        aid = run["analysis_id"]
        assert run["status"] == "ok"

        err, res = mcp.call_tool_json("get_results", {"analysis_id": aid})
        assert not err and res["result"]["status"] == "ok" and res["is_stale"] is False

        err, diag = mcp.call_tool_json("get_diagnostics", {"analysis_id": aid})
        assert not err and diag["status"] == "ok"

        err, grp = mcp.call_tool_json("create_graph", {
            "table_id": tid,
            "name": "Ca2+ Transients SuperPlot",
            "graph_type": "superplot",
            "analysis_id": aid,
            "options": {"preset": "compact_85mm"},
        })
        assert not err
        gid = grp["graph_id"]

        err, cmp_res = mcp.call_tool_json("add_comparisons", {
            "graph_id": gid,
            "analysis_id": aid,
            "bracket_format": "stars_p",
        })
        assert not err

        is_err, content = mcp.call_tool("render_preview", {"graph_id": gid, "dpi": 140, "proofing": "grayscale"})
        assert not is_err
        img_block = next(c for c in content if c["type"] == "image")
        meta = json.loads(next(c for c in content if c["type"] == "text")["text"])
        assert img_block["mimeType"] == "image/png"
        pil_img = Image.open(io.BytesIO(base64.b64decode(img_block["data"])))
        assert pil_img.width == meta["width_px"] and pil_img.height == meta["height_px"]

        err, lay = mcp.call_tool_json("create_layout", {"name": "Figure 1", "panel_ids": [f"graph:{gid}"], "grid": [1, 2]})
        assert not err
        lid = lay["layout_id"]

        for fmt in ("svg", "pdf", "png", "tiff"):
            out_file = tmp_path / f"fig1.{fmt}"
            err, exp = mcp.call_tool_json("export_figure", {"layout_id": lid, "output_path": str(out_file), "fmt": fmt})
            assert not err, exp
            assert out_file.is_file() and out_file.stat().st_size > 200

        err, aud = mcp.call_tool_json("audit_analysis", {"analysis_id": aid})
        assert not err and aud["reproducible"] is True and aud["sha_matches_current"] is True
        assert aud["has_immutable_snapshot"] is True


# ── 4. Section 10 Mandatory Scientific Guards & Permissions ──────────────────

def test_section10_scientific_guards_and_permissions(tmp_path: Path) -> None:
    db_path = tmp_path / "guards.sqlite"
    cols, rows = _nested_ca_columns_and_rows()

    with BioStatService(db_path, default_actor="python_api") as svc:
        nested_tid = svc.import_data(name="NestedGuard", columns=cols, rows=rows, table_type="nested")["table_id"]
        pid = svc.list_projects()["projects"][0]["project_id"]
        indep_tid = _seed_independent_anova_table(svc.db, pid)

        # Guard 1: Pseudoreplication blocked via MCP AND zero orphan rows created
        with _MCPStdioClient(db_path) as mcp:
            is_err, err_payload = mcp.call_tool_json("run_analysis", {
                "table_id": nested_tid,
                "method_id": "one_way_anova",
                "engine_id": "python_statsmodels",
                "role_mapping": {"value_col": "Peak_dF_F0", "group_col": "Genotype"},
            })
            assert is_err and err_payload["status"] == "blocked"
            assert "PSEUDOREPLICATION_BLOCKED" in err_payload["message"]
        assert svc.db.list_analyses(pid) == []

        # Explicit biological-unit summary is permitted and documented
        summary_res = svc.run_analysis(
            nested_tid,
            "ttest_independent",
            {"value_col": "Peak_dF_F0", "group_col": "Genotype", "subject_col": "Animal"},
            options={"summarize_by_subject_mean": True, "summary_subject_col": "Animal"},
        )
        assert summary_res["status"] == "ok"
        assert any(w.get("code") == "BIOLOGICAL_UNIT_MEAN_SUMMARY" for w in summary_res["warnings"])

        # Guard 2: Forged verified bracket blocked in both add_comparisons and update_graph
        gid = svc.create_graph(indep_tid, name="GuardGraph")["graph_id"]
        forged = [{"g1": "Ctrl", "g2": "DrugA", "source": "verified", "p": 0.0001}]
        with pytest.raises(ScientificGuardError, match="FORGED_VERIFIED_BRACKET_BLOCKED"):
            svc.add_comparisons(gid, manual_annotations=forged)
        with pytest.raises(ScientificGuardError, match="FORGED_VERIFIED_BRACKET_BLOCKED"):
            svc.update_graph(gid, options={"stat_annotations": forged})

        # Guard 3: Modifying raw dataset blocked by default, logged as blocked
        with pytest.raises(PermissionDeniedError):
            svc.update_table(indep_tid, [ColumnMeta("Group", role=ColumnRole.GROUP).to_dict(), ColumnMeta("Tau_ms", role=ColumnRole.VALUE).to_dict()], [["Ctrl", 1.0]])
        logs = svc.db.list_audit_logs(limit=20, status_filter="blocked")
        assert any(ev["tool_name"] == "update_table" for ev in logs)

        # Explicitly granting permission enables update_table, while stale expected_revision is rejected
        perms = svc.db.get_agent_permissions()
        perms.modify_original_datasets = True
        svc.db.set_agent_permissions(perms)
        indep_tbl = svc.db.get_table(indep_tid)
        with pytest.raises(RevisionConflictError):
            svc.update_table(indep_tid, [c.to_dict() for c in indep_tbl.columns], indep_tbl.rows, expected_revision=999)
        upd = svc.update_table(indep_tid, [c.to_dict() for c in indep_tbl.columns], indep_tbl.rows[:-1], expected_revision=indep_tbl.revision)
        assert upd["revision"] == indep_tbl.revision + 1

        # Guard 4: Anti-p-hacking sweep warning (2nd, 3rd) and hard block (4th) on a 2-group table
        sweep_tbl = svc.db.create_table(
            pid,
            "TwoGroupSweep",
            TableType.COLUMN,
            [ColumnMeta("Group", role=ColumnRole.GROUP), ColumnMeta("Tau_ms", role=ColumnRole.VALUE)],
            [
                ["Ctrl", 120.0], ["Ctrl", 124.0], ["Ctrl", 118.0], ["Ctrl", 122.0],
                ["DrugA", 98.0], ["DrugA", 95.0], ["DrugA", 101.0], ["DrugA", 96.0],
            ],
        )
        sweep_tid = sweep_tbl.table_id
        r1 = svc.run_analysis(sweep_tid, "ttest_independent", {"value_col": "Tau_ms", "group_col": "Group"}, engine_id="python_scipy")
        assert r1["status"] == "ok"
        assert not any(w.get("code") == "MULTIPLE_TESTING_AUDIT_WARNING" for w in r1["warnings"])
        r2 = svc.run_analysis(sweep_tid, "mann_whitney", {"value_col": "Tau_ms", "group_col": "Group"}, engine_id="python_scipy")
        assert r2["status"] == "ok"
        assert any(w.get("code") == "MULTIPLE_TESTING_AUDIT_WARNING" for w in r2["warnings"])
        r3 = svc.run_analysis(sweep_tid, "one_way_anova", {"value_col": "Tau_ms", "group_col": "Group"}, engine_id="python_statsmodels")
        assert r3["status"] == "ok"
        assert any(w.get("code") == "MULTIPLE_TESTING_AUDIT_WARNING" for w in r3["warnings"])
        with pytest.raises(ScientificGuardError, match="PHACKING_SWEEP_BLOCKED"):
            svc.run_analysis(sweep_tid, "kruskal_wallis", {"value_col": "Tau_ms", "group_col": "Group"}, engine_id="python_scipy")

        # Guard 5: Exporting stale graph/layout is blocked
        stale_tbl = svc.db.get_table(indep_tid)
        stale_g = svc.create_graph(indep_tid, name="StaleGraph")["graph_id"]
        stale_l = svc.create_layout("StaleLayout", [f"graph:{stale_g}"], project_id=pid)["layout_id"]
        svc.db.update_table_data(indep_tid, stale_tbl.columns, stale_tbl.rows[:-1], reason="make_stale")
        with pytest.raises(ExportBlockedError):
            svc.export_figure(str(tmp_path / "stale.pdf"), "pdf", graph_id=stale_g)
        with pytest.raises(ExportBlockedError):
            svc.export_figure(str(tmp_path / "stale_lay.pdf"), "pdf", layout_id=stale_l)


# ── 5. S11 Two-Way GUI <-> Agent Sync & S12 Agent Center UI ───────────────────

def test_s11_sync_optimistic_locking_and_s12_agent_center(tmp_path: Path) -> None:
    _qapp()
    db_path = tmp_path / "sync.sqlite"
    with BioStatDatabase(db_path) as db:
        pid = db.create_project("Sync Project", "")
        tid = _seed_independent_anova_table(db, pid)

    win = MainWindow(db_path=db_path)
    try:
        # S12: Agent Center tab exists at index 5 with safe defaults
        assert win.workspace_tabs.count() >= 6
        assert win.workspace_tabs.tabText(5) == "Agent Center"
        assert win.agent_center_view.chk_modify_raw.isChecked() is False

        # Toggling checkbox persists to SQLite
        win.agent_center_view.chk_modify_raw.setChecked(True)
        assert win.db.get_agent_permissions().modify_original_datasets is True
        win.agent_center_view.chk_modify_raw.setChecked(False)
        assert win.db.get_agent_permissions().modify_original_datasets is False

        # S11: External agent creates GraphSpec (rev=1) & LayoutSpec (rev=1) and queues open_in_gui
        with BioStatService(db_path, default_actor="mcp", client_name="codex_sync") as agent:
            gp = agent.create_graph(tid, name="Agent Sync Fig", graph_type="grouped_scatter", options={"preset": "compact_85mm"})
            gid = gp["graph_id"]
            assert gp["revision"] == 1
            lay = agent.create_layout("Agent Sync Layout", [f"graph:{gid}"], project_id=pid, grid=(1, 2))
            lid = lay["layout_id"]
            assert lay["revision"] == 1
            agent.open_in_gui("graph", gid)

        # GUI polls external changes & handles navigation request
        win._poll_external_workspace_changes()
        assert win._active_graph_id == gid
        assert win.workspace_tabs.currentIndex() == 3

        # GUI modifies graph -> bumps revision to 2
        g_obj = win.db.get_graph(gid)
        g_obj.options = dict(g_obj.options or {}, x_label="Custom GUI X")
        saved_gui = win.db.save_graph(g_obj, expected_revision=1)
        assert saved_gui.revision == 2

        # External agent trying stale expected_revision=1 hits RevisionConflictError
        with BioStatService(db_path, default_actor="mcp") as agent:
            with pytest.raises(RevisionConflictError):
                agent.update_graph(gid, options={"y_label": "Bad overwrite"}, expected_revision=1)
            # Re-reading rev 2 preserves GUI edit
            updated = agent.update_graph(gid, options={"y_label": "Agent Y"}, expected_revision=2)
            assert updated["revision"] == 3
            assert updated["options"]["x_label"] == "Custom GUI X"
            assert updated["options"]["y_label"] == "Agent Y"

            # Navigation to layout & agent_center
            agent.open_in_gui("layout", lid)
        win._poll_external_workspace_changes()
        assert win.workspace_tabs.currentIndex() == 4

        with BioStatService(db_path, default_actor="mcp") as agent:
            agent.open_in_gui("agent_center", "")
        win._poll_external_workspace_changes()
        assert win.workspace_tabs.currentIndex() == 5
        assert win.agent_center_view.log_table.rowCount() >= 4
    finally:
        win.close()
