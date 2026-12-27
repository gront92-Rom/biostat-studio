"""Unified headless BioStat Studio Service API (shared core for GUI, Python API, CLI, and MCP).

Scientific guarantees enforced identically for all non-GUI actors:
1. Only registered official Python/R methods may execute (no LLM-invented numbers).
2. Raw datasets cannot be overwritten unless `modify_original_datasets` is explicitly enabled.
3. Forged `source="verified"` comparison brackets are rejected unless backed by a current run.
4. Naive flat tests on nested biological-unit data are blocked (`PSEUDOREPLICATION_BLOCKED`).
5. Multiple distinct hypothesis-testing methods on the same `(table_id, revision)` trigger
   `MULTIPLE_TESTING_AUDIT_WARNING` (2nd–3rd) and block at 4th (`PHACKING_SWEEP_BLOCKED`).
6. Every call is recorded in SQLite `agent_audit_log` with status, target, timing, and warnings.
"""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

from biostat_studio.core.config import DEFAULT_DATA_DIR, RuntimeEnvironment, detect_runtime
from biostat_studio.core.database import BioStatDatabase
from biostat_studio.core.dual_view import detect_pseudoreplication, spreadsheet_to_structured
from biostat_studio.core.io_tabular import import_tabular_file, infer_column_roles
from biostat_studio.core.models import (
    AgentPermissions,
    AnalysisResult,
    AnalysisSpec,
    ColumnMeta,
    ColumnRole,
    ExportBlockedError,
    GraphSpec,
    LayoutSpec,
    PermissionDeniedError,
    RevisionConflictError,
    ScientificGuardError,
    TableData,
    TableType,
)
from biostat_studio.core.prism_pzfx import import_prism_pzfx
from biostat_studio.core.provenance import canonical_table_sha256
from biostat_studio.core.registry import ANALYSIS_METHODS, get_engine, get_method
from biostat_studio.ui.plot_engine import (
    ALL_PLOT_TYPE_ITEMS,
    LAYOUT_TEMPLATES,
    PLOT_PRESETS,
    PLOT_TYPE_ITEMS,
    audit_figure_quality,
    audit_layout_quality,
    build_default_graph_options,
    export_layout_figure,
    export_plot_figure,
    extract_stat_brackets_from_results,
    extract_verified_fit,
    infer_default_plot_type,
    list_style_presets,
    render_graph_preview_png,
    render_layout_preview_png,
)
from biostat_studio.validation.reference_cases import all_demo_tables
from biostat_studio.validation.validation_cards import VALIDATION_CARDS
from biostat_studio.workers.python_runner import run_python_analysis
from biostat_studio.workers.r_runner import run_r_analysis

FLAT_UNNESTED_METHODS = frozenset({
    "ttest_independent",
    "mann_whitney",
    "one_way_anova",
    "two_way_anova",
    "kruskal_wallis",
})

HYPOTHESIS_METHODS = frozenset({
    "ttest_independent",
    "ttest_paired",
    "mann_whitney",
    "wilcoxon_signed_rank",
    "kruskal_wallis",
    "one_way_anova",
    "two_way_anova",
    "rm_anova",
    "mixed_effects",
    "count_glmm",
})

MAX_DISTINCT_HYPOTHESIS_METHODS_PER_REVISION = 3


def summarize_by_biological_unit(
    scols: list[ColumnMeta],
    srows: list[list[Any]],
    spec: AnalysisSpec,
) -> tuple[list[ColumnMeta], list[list[Any]], dict[str, Any] | None]:
    """Explicitly collapse nested observations to 1 arithmetic mean per (subject, group/factor)."""
    opts = spec.options or {}
    if not opts.get("summarize_by_subject_mean"):
        return scols, srows, None
    subj_col = str(opts.get("summary_subject_col") or spec.role_mapping.get("subject_col") or "")
    col_idx = {c.name: i for i, c in enumerate(scols)}
    if not subj_col or subj_col not in col_idx:
        return scols, srows, None

    key_names = [subj_col]
    for rk in ("group_col", "factor_a_col", "factor_b_col"):
        cn = spec.role_mapping.get(rk)
        if cn and cn in col_idx and cn not in key_names:
            key_names.append(cn)
    val_names = [c.name for c in scols if c.role == ColumnRole.VALUE and c.name != subj_col]
    if not val_names:
        return scols, srows, None

    buckets: dict[tuple[Any, ...], dict[str, list[float]]] = {}
    key_order: list[tuple[Any, ...]] = []
    for r in srows:
        kv = tuple(r[col_idx[k]] if col_idx[k] < len(r) else None for k in key_names)
        if kv[0] is None or str(kv[0]).strip() == "":
            continue
        if kv not in buckets:
            buckets[kv] = {vn: [] for vn in val_names}
            key_order.append(kv)
        for vn in val_names:
            v = r[col_idx[vn]] if col_idx[vn] < len(r) else None
            if isinstance(v, (int, float)):
                buckets[kv][vn].append(float(v))

    out_cols = [ColumnMeta.from_dict(scols[col_idx[k]].to_dict()) for k in key_names] + [
        ColumnMeta.from_dict(scols[col_idx[v]].to_dict()) for v in val_names
    ]
    out_rows: list[list[Any]] = []
    for kv in key_order:
        rec = list(kv)
        for vn in val_names:
            arr = buckets[kv][vn]
            rec.append(sum(arr) / len(arr) if arr else None)
        out_rows.append(rec)

    n_units = len({str(kv[0]) for kv in key_order})
    warn = {
        "code": "BIOLOGICAL_UNIT_MEAN_SUMMARY",
        "severity": "info",
        "message": (
            f"Explicit biological-unit mean summary applied before testing: "
            f"{len(srows)} observations collapsed to {len(out_rows)} mean value(s) "
            f"across {n_units} biological unit(s) ({', '.join(key_names)})."
        ),
    }
    return out_cols, out_rows, warn


def _pair_key(g1: str, g2: str) -> frozenset[str]:
    return frozenset((str(g1).strip(), str(g2).strip()))


def _is_numeric_val(v: Any) -> bool:
    if isinstance(v, bool) or v is None:
        return False
    if isinstance(v, (int, float)):
        return True
    try:
        float(str(v).strip().replace(",", "."))
        return True
    except ValueError:
        return False


class BioStatService:
    """Single headless application service backing GUI, Python API, CLI, and MCP Server."""

    def __init__(
        self,
        db: BioStatDatabase | str | Path | None = None,
        *,
        runtime: RuntimeEnvironment | None = None,
        default_actor: str = "python_api",
        client_name: str = "",
        seed_if_empty: bool = False,
    ) -> None:
        if isinstance(db, BioStatDatabase):
            self.db = db
            self._owns_db = False
        else:
            target = Path(db) if db else (DEFAULT_DATA_DIR / "biostat_workspace.sqlite")
            self.db = BioStatDatabase(target)
            self._owns_db = True
        self.runtime = runtime or detect_runtime()
        self.default_actor = default_actor
        self.client_name = client_name
        if seed_if_empty and not self.db.list_projects():
            pid = self.db.create_project("BioStat Demo Workspace", "Seeded synthetic demonstration tables.")
            for name, ttype, cols, rows, notes in all_demo_tables():
                self.db.create_table(pid, name, ttype, cols, rows, notes=notes, source_info="demo_seed")

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    def __enter__(self) -> BioStatService:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ── Permissions & Audit Helpers ───────────────────────────────────────
    def _resolve_actor(self, actor: str | None) -> str:
        return str(actor or self.default_actor or "python_api")

    def _check_permission(self, actor: str, perm_name: str) -> None:
        if actor == "gui":
            return
        perms = self.db.get_agent_permissions()
        if not bool(getattr(perms, perm_name, False)):
            raise PermissionDeniedError(
                f"Permission '{perm_name}' is DISABLED for actor '{actor}'. "
                f"Enable it explicitly in BioStat Studio → Agent Center."
            )

    def _audit(
        self,
        actor: str,
        tool_name: str,
        status: str,
        t0: float,
        *,
        project_id: str = "",
        target_type: str = "",
        target_id: str = "",
        summary: str = "",
        params: dict[str, Any] | None = None,
        warnings: list[Any] | None = None,
    ) -> None:
        try:
            self.db.record_audit_log(
                actor,
                tool_name,
                status,
                client_name=self.client_name,
                project_id=project_id,
                target_type=target_type,
                target_id=target_id,
                summary=summary,
                params=params,
                warnings=warnings,
                duration_ms=(time.perf_counter() - t0) * 1000.0,
            )
        except Exception:
            pass

    def _resolve_default_project_id(self, project_id: str | None = None) -> str:
        if project_id:
            return str(project_id)
        projects = self.db.list_projects()
        if not projects:
            return self.db.create_project("BioStat Workspace", "Created via BioStatService.")
        return str(projects[0]["project_id"])

    def _verified_results_for_table(self, table_id: str, project_id: str | None = None) -> list[AnalysisResult]:
        tbl = self.db.get_table(table_id)
        pid = project_id or tbl.project_id
        out: list[AnalysisResult] = []
        for a in self.db.list_analyses(pid):
            if a["table_id"] != table_id or a["is_stale"]:
                continue
            res = self.db.get_latest_run(a["analysis_id"])
            if res is not None and res.status == "ok" and not res.is_stale:
                out.append(res)
        return out

    def _sanitize_and_verify_annotations(
        self,
        table_id: str,
        annotations: list[dict[str, Any]],
        *,
        actor: str,
    ) -> list[dict[str, Any]]:
        """Enforce Section 10 rule: agents CANNOT forge `source='verified'` brackets."""
        if not annotations:
            return []
        verified_pool = extract_stat_brackets_from_results(self._verified_results_for_table(table_id))
        out: list[dict[str, Any]] = []
        for ann in annotations:
            item = dict(ann)
            src = str(item.get("source", "manual") or "manual").lower()
            if src == "verified":
                pk = _pair_key(str(item.get("g1", "")), str(item.get("g2", "")))
                req_run = str(item.get("run_id", "") or "")
                match = next(
                    (
                        b
                        for b in verified_pool
                        if _pair_key(b["g1"], b["g2"]) == pk and (not req_run or b.get("run_id") == req_run)
                    ),
                    None,
                )
                if match is None:
                    raise ScientificGuardError(
                        f"FORGED_VERIFIED_BRACKET_BLOCKED: No current verified analysis run backs "
                        f"({item.get('g1')} vs {item.get('g2')}, run_id={req_run!r}) on table '{table_id}'. "
                        f"Use source='manual' or run a verified analysis first."
                    )
                # Always overwrite p and provenance strictly from the verified database run
                item["g1"] = match["g1"]
                item["g2"] = match["g2"]
                item["p"] = float(match["p"])
                item["run_id"] = str(match.get("run_id", ""))
                item["analysis_id"] = str(match.get("analysis_id", ""))
                item["method_id"] = str(match.get("method_id", ""))
                item["source"] = "verified"
            else:
                item["source"] = "manual"
            out.append(item)
        return out

    def _build_panel_source_map(self, project_id: str) -> dict[str, dict[str, Any]]:
        sources: dict[str, dict[str, Any]] = {}
        analyses_by_tbl: dict[str, list[dict[str, Any]]] = {}
        for a in self.db.list_analyses(project_id):
            analyses_by_tbl.setdefault(a["table_id"], []).append(a)
        active_tables = self.db.list_tables(project_id)
        active_tbl_ids = {t["table_id"] for t in active_tables}

        for gp in self.db.list_graphs(project_id):
            if gp.table_id not in active_tbl_ids:
                continue
            tbl = self.db.get_table(gp.table_id)
            scols, srows = spreadsheet_to_structured(tbl)
            linked = self.db.get_latest_run(gp.analysis_id) if gp.analysis_id else None
            has_err = bool(linked and linked.status != "ok")
            res_pool = [linked, *self._verified_results_for_table(gp.table_id, project_id)]
            g_title = gp.name if gp.name.lower().startswith("fig") else f"Fig: {gp.name}"
            sources[f"graph:{gp.graph_id}"] = {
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
            }
        for t in active_tables:
            tbl = self.db.get_table(t["table_id"])
            scols, srows = spreadsheet_to_structured(tbl)
            anls = analyses_by_tbl.get(t["table_id"], [])
            is_stale = any(a["is_stale"] for a in anls)
            has_err = any(
                (self.db.get_latest_run(a["analysis_id"]) or type("X", (), {"status": "ok"})()).status != "ok"
                for a in anls
            )
            def_ptype = infer_default_plot_type(tbl.table_type, scols, srows)
            v_res = self._verified_results_for_table(tbl.table_id, project_id)
            sources[t["table_id"]] = {
                "id": t["table_id"],
                "title": f"Table: {tbl.name}",
                "cols": scols,
                "rows": srows,
                "ptype": def_ptype,
                "style": build_default_graph_options(tbl.name, tbl.table_type, scols, srows, def_ptype, available_results=v_res),
                "verified_fit": None,
                "stat_brackets": extract_stat_brackets_from_results(v_res),
                "is_stale": is_stale,
                "has_error": has_err,
            }
        return sources

    # ── Core Shared Execution Engine (GUI + Python API + CLI + MCP) ───────
    def execute_analysis_spec(
        self,
        spec: AnalysisSpec,
        *,
        actor: str | None = None,
        client_name: str | None = None,
        enforce_guards: bool | None = None,
    ) -> AnalysisResult:
        """Execute a registered AnalysisSpec through isolated Python/R workers and persist run."""
        t0 = time.perf_counter()
        eff_actor = self._resolve_actor(actor)
        strict = (eff_actor != "gui") if enforce_guards is None else bool(enforce_guards)

        tbl = self.db.get_table(spec.table_id)
        excl_set = {(int(r), int(c)) for r, c in tbl.excluded_cells}
        bounds = (spec.options or {}).get("selection_bounds")
        auto_attached: list[str] = []
        if bounds and len(bounds) == 4:
            r0, r1, c0, c1 = [int(x) for x in bounds]
            hi_c = min(c1 + 1, len(tbl.columns))
            selected_idx = list(range(c0, hi_c))
            id_roles = ("subject", "subunit", "offset", "label")
            prefix_idx = [i for i, col in enumerate(tbl.columns) if i not in selected_idx and col.role.value in id_roles]
            auto_attached = [tbl.columns[i].name for i in prefix_idx]
            keep_idx = prefix_idx + selected_idx
            sub_cols = [tbl.columns[i] for i in keep_idx]
            sub_rows = [
                [None if (r, i) in excl_set else tbl.rows[r][i] for i in keep_idx]
                for r in range(r0, min(r1 + 1, len(tbl.rows)))
            ]
            run_tbl = TableData(tbl.table_id, tbl.project_id, tbl.name, tbl.table_type, sub_cols, sub_rows)
            input_sha = canonical_table_sha256(sub_cols, sub_rows)
        else:
            masked_rows = [
                [None if (r, c) in excl_set else val for c, val in enumerate(row)]
                for r, row in enumerate(tbl.rows)
            ]
            run_tbl = TableData(tbl.table_id, tbl.project_id, tbl.name, tbl.table_type, tbl.columns, masked_rows)
            input_sha = canonical_table_sha256(tbl.columns, masked_rows) if excl_set else tbl.data_sha256

        scols, srows = spreadsheet_to_structured(run_tbl, drop_missing_values=False)

        # Scientific guards for non-GUI automated callers
        prior_hyp = self._check_analysis_guards(spec, tbl, scols, srows) if strict else []

        scols, srows, bio_warn = summarize_by_biological_unit(scols, srows, spec)
        eng = get_engine(spec.method_id, spec.engine_id)
        if eng.runtime == "python":
            res = run_python_analysis(spec, scols, srows, tbl.revision, input_sha)
        else:
            res = run_r_analysis(spec, scols, srows, tbl.revision, input_sha, self.runtime.rscript_exe)

        if bio_warn is not None:
            res.warnings.insert(0, bio_warn)
            res.provenance["biological_unit_summary"] = True
            res.provenance["summary_subject_col"] = spec.options.get("summary_subject_col")
            if bio_warn["message"] not in res.methods_text_en:
                res.methods_text_en += f" {bio_warn['message']}"
                res.methods_text_ru += f" {bio_warn['message']}"
        if prior_hyp:
            mt_msg = (
                f"MULTIPLE_TESTING_AUDIT_WARNING: Prior hypothesis test(s) already run on "
                f"rev {tbl.revision}: {', '.join(prior_hyp)}. Document pre-specified primary test "
                f"to avoid p-hacking."
            )
            res.warnings.append({
                "code": "MULTIPLE_TESTING_AUDIT_WARNING",
                "severity": "warning",
                "message": mt_msg,
            })
            res.provenance["prior_hypothesis_methods"] = prior_hyp
            res.methods_text_en += f" {mt_msg}"
            res.methods_text_ru += f" {mt_msg}"
        if excl_set:
            res.warnings.insert(0, {
                "code": "PRISM_EXCLUDED_MASKED",
                "severity": "warning",
                "message": f"{len(excl_set)} cell(s) flagged excluded were masked from analysis while retained verbatim in raw storage.",
            })
        if bounds:
            res.provenance["selection_bounds"] = list(bounds)
            res.provenance["slice_sha256"] = input_sha
            if auto_attached:
                res.provenance["auto_attached_id_cols"] = auto_attached
        res.provenance["actor"] = eff_actor
        if client_name or self.client_name:
            res.provenance["client_name"] = client_name or self.client_name

        self.db.record_analysis_run(res, table_sha_at_run=tbl.data_sha256)
        self._audit(
            eff_actor,
            "run_analysis",
            res.status,
            t0,
            project_id=tbl.project_id,
            target_type="analysis",
            target_id=spec.analysis_id,
            summary=f"{spec.method_id} ({spec.engine_id}) -> {res.status}",
            params={"table_id": spec.table_id, "method_id": spec.method_id, "engine_id": spec.engine_id, "role_mapping": spec.role_mapping, "options": spec.options},
            warnings=res.warnings,
        )
        return res

    # ── 17 Agent Tools + Permission-Guarded Table Mutation ────────────────

    def list_projects(self, *, actor: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        projects = self.db.list_projects()
        enriched: list[dict[str, Any]] = []
        for p in projects:
            pid = p["project_id"]
            enriched.append({
                "project_id": pid,
                "name": p["name"],
                "notes": p["notes"],
                "updated_utc": p["updated_utc"],
                "tables": [
                    {
                        "table_id": t["table_id"],
                        "name": t["name"],
                        "table_type": t["table_type"],
                        "revision": t["revision"],
                        "sha256": t["data_sha256"][:12],
                    }
                    for t in self.db.list_tables(pid)
                ],
                "analyses": [
                    {
                        "analysis_id": a["analysis_id"],
                        "table_id": a["table_id"],
                        "name": a["name"],
                        "method_id": a["method_id"],
                        "engine_id": a["engine_id"],
                        "is_stale": a["is_stale"],
                        "latest_run_id": a["latest_run_id"],
                    }
                    for a in self.db.list_analyses(pid)
                ],
                "graphs": [g.to_dict() for g in self.db.list_graphs(pid)],
                "layouts": [l.to_dict() for l in self.db.list_layouts(pid)],
            })
        self._audit(eff, "list_projects", "ok", t0, summary=f"{len(enriched)} project(s)")
        return {"projects": enriched, "db_path": str(self.db.db_path)}

    def list_methods(self, *, actor: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        methods_out: list[dict[str, Any]] = []
        for m in ANALYSIS_METHODS:
            vc = VALIDATION_CARDS.get(m.method_id)
            engines = []
            for e in m.engines:
                avail = True if e.runtime == "python" else bool(self.runtime.rscript_exe)
                engines.append({
                    "engine_id": e.engine_id,
                    "label": e.label,
                    "runtime": e.runtime,
                    "packages": list(e.packages),
                    "function_ref": e.function_ref,
                    "is_primary": e.is_primary,
                    "available": avail,
                })
            methods_out.append({
                "method_id": m.method_id,
                "title": m.title,
                "category": m.category,
                "description": m.description,
                "required_roles": list(m.required_roles),
                "optional_roles": list(m.optional_roles),
                "default_options": dict(m.default_options),
                "supports_multiplicity": m.supports_multiplicity,
                "allowed_multiplicity": list(m.allowed_multiplicity),
                "engines": engines,
                "validation": {
                    "python_status": vc.python_status if vc else "unvalidated",
                    "r_status": vc.r_status if vc else "unvalidated",
                    "prism_status": vc.prism_status if vc else "unvalidated",
                    "tolerance": vc.numerical_tolerance if vc else "",
                },
            })
        self._audit(eff, "list_methods", "ok", t0, summary=f"{len(methods_out)} methods")
        return {
            "methods": methods_out,
            "runtime": {
                "python_version": self.runtime.python_version,
                "rscript_exe": self.runtime.rscript_exe,
                "r_available": bool(self.runtime.rscript_exe),
            },
            "plot_types": [{"key": k, "label": lbl} for lbl, k in ALL_PLOT_TYPE_ITEMS],
            "layout_templates": [{"key": k, "label": v["label"], "grid": list(v["grid"]), "n_panels": v["n_panels"]} for k, v in LAYOUT_TEMPLATES.items()],
            "presets": [{"key": k, "width_mm": p.width_mm, "height_mm": p.height_mm, "label": p.label} for k, p in PLOT_PRESETS.items()],
        }

    def import_data(
        self,
        *,
        project_id: str | None = None,
        name: str | None = None,
        file_path: str | None = None,
        columns: list[dict[str, Any]] | None = None,
        rows: list[list[Any]] | None = None,
        table_type: str | None = None,
        decimal_separator: str = ".",
        notes: str = "",
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Import a file (CSV/TSV/XLSX/PZFX) or structured rows into a NEW table with locked rev 1 snapshot."""
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        pid = self._resolve_default_project_id(project_id)

        if file_path:
            p = Path(file_path)
            if not p.is_file():
                raise FileNotFoundError(f"Data file not found: {file_path}")
            if p.suffix.lower() == ".pzfx":
                parsed = import_prism_pzfx(p)
                if not parsed:
                    raise ValueError(f"PZFX file contains no readable tables: {file_path}")
                created_tables = []
                for pt in parsed:
                    t = self.db.create_table(
                        pid,
                        name or pt.title,
                        pt.table_type,
                        pt.columns,
                        pt.rows,
                        notes=notes or pt.note,
                        source_info=f"agent_import_pzfx:{p.name}",
                        excluded_cells=pt.excluded_cells,
                    )
                    created_tables.append({
                        "table_id": t.table_id,
                        "name": t.name,
                        "table_type": t.table_type.value,
                        "row_count": t.row_count,
                        "col_count": t.col_count,
                        "revision": t.revision,
                        "data_sha256": t.data_sha256,
                    })
                self._audit(eff, "import_data", "ok", t0, project_id=pid, target_type="table", target_id=created_tables[0]["table_id"], summary=f"Imported {len(created_tables)} PZFX table(s)")
                return {"project_id": pid, "tables": created_tables, "table_id": created_tables[0]["table_id"]}
            cols, parsed_rows = import_tabular_file(p, has_header=True, decimal_separator=decimal_separator)
            ttype = TableType(table_type) if table_type else TableType.COLUMN
            roles = infer_column_roles([c.name for c in cols], parsed_rows, table_type=ttype)
            cols = [ColumnMeta(c.name, role=r, group_header=c.group_header, subgroup_header=c.subgroup_header, unit_level=c.unit_level, dtype_hint=c.dtype_hint) for c, r in zip(cols, roles)]
            if ttype == TableType.COLUMN and any(c.role == ColumnRole.SUBJECT for c in cols):
                ttype = TableType.NESTED
            tbl_name = name or p.stem
            src_info = f"agent_import:{p.name}"
        elif columns is not None and rows is not None:
            cols = [ColumnMeta.from_dict(c) if isinstance(c, dict) else ColumnMeta(str(c)) for c in columns]
            parsed_rows = [list(r) for r in rows]
            ttype = TableType(table_type) if table_type else (
                TableType.NESTED if any(c.role == ColumnRole.SUBJECT for c in cols) else TableType.COLUMN
            )
            tbl_name = name or "Imported table"
            src_info = f"agent_import_inline:{eff}"
        else:
            raise ValueError("Provide either 'file_path' or both 'columns' and 'rows'.")

        tbl = self.db.create_table(pid, tbl_name, ttype, cols, parsed_rows, notes=notes, source_info=src_info)
        self._audit(
            eff,
            "import_data",
            "ok",
            t0,
            project_id=pid,
            target_type="table",
            target_id=tbl.table_id,
            summary=f"Imported '{tbl.name}' ({tbl.row_count}×{tbl.col_count})",
            params={"name": tbl.name, "table_type": tbl.table_type.value, "source": src_info},
        )
        return {
            "project_id": pid,
            "table_id": tbl.table_id,
            "name": tbl.name,
            "table_type": tbl.table_type.value,
            "row_count": tbl.row_count,
            "col_count": tbl.col_count,
            "revision": tbl.revision,
            "data_sha256": tbl.data_sha256,
            "columns": [c.to_dict() for c in tbl.columns],
        }

    def update_table(
        self,
        table_id: str,
        columns: list[dict[str, Any]],
        rows: list[list[Any]],
        *,
        expected_revision: int | None = None,
        reason: str = "agent_edit",
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Permission-guarded dataset modification (disabled by default for all non-GUI actors)."""
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        try:
            self._check_permission(eff, "modify_original_datasets")
            col_objs = [ColumnMeta.from_dict(c) for c in columns]
            updated = self.db.update_table_data(
                table_id,
                col_objs,
                rows,
                reason=reason,
                expected_revision=expected_revision,
            )
        except Exception as exc:
            self._audit(eff, "update_table", "blocked", t0, target_type="table", target_id=table_id, summary=str(exc))
            raise
        self._audit(
            eff,
            "update_table",
            "ok",
            t0,
            project_id=updated.project_id,
            target_type="table",
            target_id=table_id,
            summary=f"Updated to rev {updated.revision}",
        )
        return {
            "table_id": updated.table_id,
            "revision": updated.revision,
            "data_sha256": updated.data_sha256,
            "row_count": updated.row_count,
            "col_count": updated.col_count,
        }

    def inspect_dataset(self, table_id: str, *, sample_rows: int = 8, actor: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        tbl = self.db.get_table(table_id)
        scols, srows = spreadsheet_to_structured(tbl, drop_missing_values=False)
        pseudo = detect_pseudoreplication(scols, srows)

        col_summaries = []
        for idx, c in enumerate(scols):
            vals = [r[idx] if idx < len(r) else None for r in srows]
            non_null = [v for v in vals if v is not None and str(v).strip() != ""]
            n_missing = len(vals) - len(non_null)
            uniq = list(dict.fromkeys(str(v) for v in non_null))
            col_summaries.append({
                "name": c.name,
                "role": c.role.value,
                "unit_level": c.unit_level,
                "n_valid": len(non_null),
                "n_missing": n_missing,
                "n_unique": len(uniq),
                "sample_values": uniq[:6],
            })

        self._audit(eff, "inspect_dataset", "ok", t0, project_id=tbl.project_id, target_type="table", target_id=table_id, summary=f"{tbl.name} ({tbl.row_count}×{tbl.col_count})")
        return {
            "table_id": tbl.table_id,
            "project_id": tbl.project_id,
            "name": tbl.name,
            "table_type": tbl.table_type.value,
            "revision": tbl.revision,
            "data_sha256": tbl.data_sha256,
            "wide_shape": [tbl.row_count, tbl.col_count],
            "structured_shape": [len(srows), len(scols)],
            "excluded_cell_count": len(tbl.excluded_cells),
            "columns": [c.to_dict() for c in tbl.columns],
            "structured_columns": col_summaries,
            "pseudoreplication": {
                "is_detected": pseudo.is_detected,
                "subject_col": pseudo.subject_col,
                "subunit_col": pseudo.subunit_col,
                "n_observations": pseudo.n_observations,
                "n_units": pseudo.n_units,
                "min_obs_per_unit": pseudo.min_obs_per_unit,
                "median_obs_per_unit": pseudo.median_obs_per_unit,
                "max_obs_per_unit": pseudo.max_obs_per_unit,
                "message": pseudo.message,
            },
            "sample_rows": srows[: max(0, int(sample_rows))],
            "snapshots": self.db.list_snapshots(table_id),
        }

    def validate_dataset(self, table_id: str, *, actor: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        tbl = self.db.get_table(table_id)
        scols, srows = spreadsheet_to_structured(tbl, drop_missing_values=False)
        pseudo = detect_pseudoreplication(scols, srows)

        issues: list[dict[str, str]] = []
        val_cols = [c for c in scols if c.role == ColumnRole.VALUE]
        grp_cols = [c for c in scols if c.role in (ColumnRole.GROUP, ColumnRole.FACTOR)]
        subj_cols = [c for c in scols if c.role == ColumnRole.SUBJECT]
        x_cols = [c for c in scols if c.role == ColumnRole.TIME_OR_DOSE]

        if not val_cols:
            issues.append({"code": "MISSING_VALUE_ROLE", "severity": "error", "message": "No VALUE (Y) column assigned."})
        if pseudo.is_detected:
            issues.append({"code": "PSEUDOREPLICATION_RISK", "severity": "warning", "message": pseudo.message})

        if val_cols:
            vi = scols.index(val_cols[0])
            n_miss = sum(1 for r in srows if vi >= len(r) or r[vi] is None or str(r[vi]).strip() == "")
            n_nonnum = sum(1 for r in srows if vi < len(r) and r[vi] is not None and str(r[vi]).strip() != "" and not _is_numeric_val(r[vi]))
            if n_miss > 0:
                issues.append({"code": "MISSING_VALUES_PRESENT", "severity": "info", "message": f"{n_miss} missing cell(s) preserved as missing (never imputed as 0)."})
            if n_nonnum > 0:
                issues.append({"code": "NON_NUMERIC_VALUES", "severity": "error", "message": f"{n_nonnum} non-numeric token(s) in '{val_cols[0].name}'."})

        group_sizes: dict[str, int] = {}
        if grp_cols and val_cols:
            gi = scols.index(grp_cols[0])
            vi = scols.index(val_cols[0])
            for r in srows:
                gv = r[gi] if gi < len(r) else None
                yv = r[vi] if vi < len(r) else None
                if gv is not None and yv is not None and _is_numeric_val(yv):
                    k = str(gv)
                    group_sizes[k] = group_sizes.get(k, 0) + 1
            if group_sizes and min(group_sizes.values()) < 3:
                issues.append({"code": "VERY_SMALL_GROUP_N", "severity": "warning", "message": f"Very small group count detected: {group_sizes}."})

        paired_design = False
        if subj_cols and grp_cols:
            si = scols.index(subj_cols[0])
            gi = scols.index(grp_cols[0])
            seen: dict[str, set[str]] = {}
            for r in srows:
                sv = r[si] if si < len(r) else None
                gv = r[gi] if gi < len(r) else None
                if sv is not None and gv is not None:
                    seen.setdefault(str(sv), set()).add(str(gv))
            paired_design = any(len(gs) >= 2 for gs in seen.values())

        has_err = any(i["severity"] == "error" for i in issues)
        self._audit(eff, "validate_dataset", "warning" if issues else "ok", t0, project_id=tbl.project_id, target_type="table", target_id=table_id, summary=f"{len(issues)} issue(s), nested={pseudo.is_detected}")
        return {
            "table_id": table_id,
            "revision": tbl.revision,
            "is_valid": not has_err,
            "has_missing": any(i["code"] == "MISSING_VALUES_PRESENT" for i in issues),
            "is_nested": pseudo.is_detected,
            "is_paired_design": paired_design,
            "has_time_or_dose": bool(x_cols),
            "group_sizes": group_sizes,
            "n_units": pseudo.n_units,
            "n_observations": len(srows),
            "issues": issues,
        }

    def recommend_analysis(self, table_id: str, *, actor: str | None = None) -> dict[str, Any]:
        """Purely structural design-based recommendation (NEVER computes p-values)."""
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        val = self.validate_dataset(table_id, actor=eff)
        tbl = self.db.get_table(table_id)
        scols, _srows = spreadsheet_to_structured(tbl, drop_missing_values=False)

        vcol = next((c.name for c in scols if c.role == ColumnRole.VALUE), None)
        gcols = [c.name for c in scols if c.role in (ColumnRole.GROUP, ColumnRole.FACTOR)]
        scol = next((c.name for c in scols if c.role == ColumnRole.SUBJECT), None)
        xcol = next((c.name for c in scols if c.role == ColumnRole.TIME_OR_DOSE), None)
        ocol = next((c.name for c in scols if c.role == ColumnRole.OFFSET), None)
        n_groups = len(val["group_sizes"])

        recs: list[dict[str, Any]] = []
        r_avail = bool(self.runtime.rscript_exe)
        if ocol and vcol and gcols:
            recs.append({
                "method_id": "count_glmm",
                "engine_id": "r_glmmtmb" if r_avail else "python_statsmodels",
                "role_mapping": {"value_col": vcol, "group_col": gcols[0], "subject_col": scol or "", "offset_col": ocol},
                "rationale": f"Exposure offset '{ocol}' detected — count GLMM models event rates with log(offset).",
                "recommended_plot": "superplot" if val["is_nested"] else "grouped_scatter",
                "recommended_cardiac_plot": "spark_rate",
            })
        elif tbl.table_type == TableType.XY and xcol and vcol:
            recs.append({
                "method_id": "dose_response",
                "engine_id": "r_drc" if r_avail else "python_scipy",
                "role_mapping": {"x_col": xcol, "y_col": vcol, "group_col": gcols[0] if gcols else ""},
                "rationale": f"XY table with numeric '{xcol}' and '{vcol}' — fit LL.4 dose–response or nonlinear regression.",
                "recommended_plot": "xy",
            })
            recs.append({
                "method_id": "correlation",
                "engine_id": "python_scipy",
                "role_mapping": {"x_col": xcol, "y_col": vcol, "subject_col": scol or ""},
                "rationale": "Alternative bivariate correlation without curve parameterization.",
                "recommended_plot": "xy",
            })
        elif val["is_nested"] and scol and vcol and gcols:
            roles: dict[str, Any] = {"value_col": vcol, "group_col": gcols[0], "subject_col": scol}
            if len(gcols) >= 2:
                roles["factor_b_col"] = gcols[1]
            recs.append({
                "method_id": "mixed_effects",
                "engine_id": "r_lme4" if r_avail else "python_statsmodels",
                "role_mapping": roles,
                "rationale": (
                    f"Nested observations detected ({val['n_observations']} obs in {val['n_units']} '{scol}' units). "
                    f"Hierarchical LMM (1|{scol}) prevents pseudoreplication."
                ),
                "recommended_plot": "superplot",
            })
        elif val["is_paired_design"] and scol and vcol and gcols:
            if n_groups == 2:
                recs.append({
                    "method_id": "ttest_paired",
                    "engine_id": "python_scipy",
                    "role_mapping": {"value_col": vcol, "group_col": gcols[0], "subject_col": scol},
                    "rationale": "1:1 paired 2-group design — use paired t-test (or Wilcoxon signed-rank).",
                    "recommended_plot": "paired",
                })
            else:
                recs.append({
                    "method_id": "rm_anova",
                    "engine_id": "r_afex" if r_avail else "python_pingouin",
                    "role_mapping": {"value_col": vcol, "group_col": gcols[0], "subject_col": scol},
                    "rationale": f"Repeated-measures design across {n_groups} levels on '{scol}'.",
                    "recommended_plot": "paired",
                })
        elif n_groups == 2 and vcol and gcols:
            recs.append({
                "method_id": "ttest_independent",
                "engine_id": "python_scipy",
                "role_mapping": {"value_col": vcol, "group_col": gcols[0]},
                "rationale": "Two independent groups — Welch t-test default (no equal-variance assumption).",
                "recommended_plot": "grouped_scatter",
            })
        elif n_groups >= 3 and vcol and gcols:
            recs.append({
                "method_id": "one_way_anova",
                "engine_id": "r_afex_car" if r_avail else "python_statsmodels",
                "role_mapping": {"value_col": vcol, "group_col": gcols[0]},
                "rationale": f"{n_groups} independent groups — Type III One-way ANOVA with multiplicity correction.",
                "recommended_plot": "grouped_scatter",
            })
        else:
            recs.append({
                "method_id": "descriptive_stats",
                "engine_id": "python_scipy",
                "role_mapping": {"value_col": vcol or "", "group_col": gcols[0] if gcols else ""},
                "rationale": "Fallback summary statistics until column roles are clarified.",
                "recommended_plot": "grouped_scatter",
            })

        self._audit(eff, "recommend_analysis", "ok", t0, project_id=tbl.project_id, target_type="table", target_id=table_id, summary=f"Primary: {recs[0]['method_id']}")
        return {
            "table_id": table_id,
            "is_nested": val["is_nested"],
            "is_paired_design": val["is_paired_design"],
            "note": "Recommendation is based strictly on experimental design & roles (zero p-value peeking).",
            "recommendations": recs,
        }

    def _check_analysis_guards(
        self,
        spec: AnalysisSpec,
        tbl: TableData,
        scols: list[ColumnMeta],
        srows: list[list[Any]],
    ) -> list[str]:
        if spec.method_id in FLAT_UNNESTED_METHODS and not (spec.options or {}).get("summarize_by_subject_mean"):
            subj_col = (spec.role_mapping or {}).get("subject_col") or None
            grp_col = (spec.role_mapping or {}).get("group_col") or (spec.role_mapping or {}).get("factor_a_col") or None
            rep = detect_pseudoreplication(scols, srows, subject_col=subj_col, condition_col=grp_col)
            if rep.is_detected:
                raise ScientificGuardError(
                    f"PSEUDOREPLICATION_BLOCKED: {rep.n_observations} observations across {rep.n_units} "
                    f"biological units ('{rep.subject_col}', max {rep.max_obs_per_unit} replicates). "
                    f"Flat test '{spec.method_id}' is forbidden on nested data. Use 'mixed_effects', "
                    f"'count_glmm', or explicitly pass options={{'summarize_by_subject_mean': True}}."
                )
        prior_hyp: list[str] = []
        if spec.method_id in HYPOTHESIS_METHODS:
            existing_methods = [
                m
                for m in self.db.count_distinct_hypothesis_methods_on_revision(tbl.table_id, tbl.revision)
                if m in HYPOTHESIS_METHODS
            ]
            prior_hyp = [m for m in existing_methods if m != spec.method_id]
            distinct_after = set(existing_methods) | {spec.method_id}
            if len(distinct_after) > MAX_DISTINCT_HYPOTHESIS_METHODS_PER_REVISION:
                raise ScientificGuardError(
                    f"PHACKING_SWEEP_BLOCKED: Attempted {len(distinct_after)} distinct hypothesis tests "
                    f"({sorted(distinct_after)}) on table '{tbl.table_id}' rev {tbl.revision}. "
                    f"Automated test sweeping is forbidden (limit={MAX_DISTINCT_HYPOTHESIS_METHODS_PER_REVISION})."
                )
        return prior_hyp

    def run_analysis(
        self,
        table_id: str,
        method_id: str,
        role_mapping: dict[str, Any],
        *,
        engine_id: str | None = None,
        options: dict[str, Any] | None = None,
        name: str | None = None,
        analysis_id: str = "",
        actor: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        try:
            self._check_permission(eff, "run_analysis")
            mdef = get_method(method_id)
            chosen_engine = engine_id or mdef.engines[0].engine_id
            get_engine(method_id, chosen_engine)
            tbl = self.db.get_table(table_id)
            merged_opts = dict(mdef.default_options)
            merged_opts.update(options or {})
            spec = AnalysisSpec(
                analysis_id=analysis_id,
                project_id=tbl.project_id,
                table_id=table_id,
                name=name or f"{mdef.title} — {tbl.name}",
                method_id=method_id,
                engine_id=chosen_engine,
                role_mapping=dict(role_mapping),
                options=merged_opts,
            )
            if eff != "gui":
                scols_pre, srows_pre = spreadsheet_to_structured(tbl, drop_missing_values=False)
                self._check_analysis_guards(spec, tbl, scols_pre, srows_pre)
            saved = self.db.save_analysis_spec(spec)
            res = self.execute_analysis_spec(saved, actor=eff)
        except Exception as exc:
            self._audit(eff, "run_analysis", "blocked", t0, target_type="table", target_id=table_id, summary=str(exc), params={"method_id": method_id, "engine_id": engine_id})
            raise
        return res.to_dict()

    def get_results(self, analysis_id: str, *, actor: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        spec, is_stale, latest_run_id = self.db.get_analysis_spec(analysis_id)
        res = self.db.get_latest_run(analysis_id)
        self._audit(eff, "get_results", "ok", t0, project_id=spec.project_id, target_type="analysis", target_id=analysis_id, summary=f"run={latest_run_id} stale={is_stale}")
        return {
            "analysis": spec.to_dict(),
            "is_stale": is_stale,
            "latest_run_id": latest_run_id,
            "result": res.to_dict() if res else None,
        }

    def get_diagnostics(self, analysis_id: str, *, actor: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        spec, is_stale, _rid = self.db.get_analysis_spec(analysis_id)
        res = self.db.get_latest_run(analysis_id)
        if res is None:
            return {"analysis_id": analysis_id, "status": "not_run", "assumptions": [], "warnings": [], "is_stale": True}
        conv = res.metrics.get("converged")
        is_sing = res.metrics.get("is_singular")
        self._audit(eff, "get_diagnostics", "ok", t0, project_id=spec.project_id, target_type="analysis", target_id=analysis_id, summary=f"{len(res.assumptions)} checks, {len(res.warnings)} warnings")
        return {
            "analysis_id": analysis_id,
            "run_id": res.run_id,
            "status": res.status,
            "is_stale": is_stale,
            "converged": conv,
            "is_singular": is_sing,
            "assumptions": res.assumptions,
            "warnings": res.warnings,
            "validated_status": res.validated_status,
            "error_code": res.error_code,
            "error_message": res.error_message,
        }

    def create_graph(
        self,
        table_id: str,
        *,
        name: str | None = None,
        graph_type: str | None = None,
        analysis_id: str | None = None,
        options: dict[str, Any] | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        try:
            self._check_permission(eff, "edit_graphs")
            tbl = self.db.get_table(table_id)
            scols, srows = spreadsheet_to_structured(tbl)
            linked = self.db.get_latest_run(analysis_id) if analysis_id else None
            v_res = self._verified_results_for_table(table_id, tbl.project_id)
            gtype = graph_type or infer_default_plot_type(tbl.table_type, scols, srows, linked_result=linked)
            defaults = build_default_graph_options(
                tbl.name, tbl.table_type, scols, srows, gtype, linked_result=linked, available_results=v_res
            )
            opts = {**defaults, **dict(options or {})}
            if "stat_annotations" in opts and isinstance(opts["stat_annotations"], list):
                opts["stat_annotations"] = self._sanitize_and_verify_annotations(table_id, opts["stat_annotations"], actor=eff)
            is_stale = bool(linked.is_stale) if linked else False
            gp = self.db.save_graph(
                GraphSpec(
                    graph_id="",
                    project_id=tbl.project_id,
                    table_id=table_id,
                    analysis_id=analysis_id or None,
                    name=name or f"Fig — {tbl.name}",
                    graph_type=gtype,
                    options=opts,
                    is_stale=is_stale,
                )
            )
        except Exception as exc:
            self._audit(eff, "create_graph", "blocked", t0, target_type="table", target_id=table_id, summary=str(exc))
            raise
        self._audit(eff, "create_graph", "ok", t0, project_id=gp.project_id, target_type="graph", target_id=gp.graph_id, summary=f"{gp.graph_type} (rev {gp.revision})")
        return gp.to_dict()

    def update_graph(
        self,
        graph_id: str,
        *,
        name: str | None = None,
        graph_type: str | None = None,
        analysis_id: str | None = None,
        options: dict[str, Any] | None = None,
        expected_revision: int | None = None,
        merge_options: bool = True,
        actor: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        try:
            self._check_permission(eff, "edit_graphs")
            gp = self.db.get_graph(graph_id)
            new_opts = dict(gp.options) if merge_options else {}
            if options:
                new_opts.update(options)
            if "stat_annotations" in new_opts and isinstance(new_opts["stat_annotations"], list):
                new_opts["stat_annotations"] = self._sanitize_and_verify_annotations(gp.table_id, new_opts["stat_annotations"], actor=eff)
            if name is not None:
                gp.name = name
            if graph_type is not None:
                gp.graph_type = graph_type
            if analysis_id is not None:
                gp.analysis_id = analysis_id or None
            gp.options = new_opts
            saved = self.db.save_graph(gp, expected_revision=expected_revision)
        except Exception as exc:
            self._audit(eff, "update_graph", "blocked", t0, target_type="graph", target_id=graph_id, summary=str(exc))
            raise
        self._audit(eff, "update_graph", "ok", t0, project_id=saved.project_id, target_type="graph", target_id=saved.graph_id, summary=f"Updated to rev {saved.revision}")
        return saved.to_dict()

    def add_comparisons(
        self,
        graph_id: str,
        *,
        analysis_id: str | None = None,
        significant_only: bool = False,
        manual_annotations: list[dict[str, Any]] | None = None,
        bracket_format: str | None = None,
        bracket_line_style: str | None = None,
        hide_ns: bool | None = None,
        expected_revision: int | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Attach verified brackets from a current analysis run (and/or explicit manual annotations)."""
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        try:
            self._check_permission(eff, "edit_graphs")
            gp = self.db.get_graph(graph_id)
            existing = list((gp.options or {}).get("stat_annotations") or [])
            added_verified = 0
            added_manual = 0

            if manual_annotations:
                checked = self._sanitize_and_verify_annotations(gp.table_id, manual_annotations, actor=eff)
                for item in checked:
                    if item.get("source") == "verified":
                        added_verified += 1
                    else:
                        added_manual += 1
                    existing.append(item)

            if analysis_id or not manual_annotations:
                target_aid = analysis_id or gp.analysis_id
                if target_aid:
                    res = self.db.get_latest_run(target_aid)
                    if res is None or res.status != "ok" or res.is_stale:
                        raise ScientificGuardError(
                            f"Analysis '{target_aid}' is missing, failed, or STALE — re-run before adding verified brackets."
                        )
                    pool = extract_stat_brackets_from_results([res])
                else:
                    pool = extract_stat_brackets_from_results(self._verified_results_for_table(gp.table_id, gp.project_id))
                seen = {(_pair_key(a.get("g1", ""), a.get("g2", "")), str(a.get("run_id", ""))) for a in existing if a.get("source") == "verified"}
                for br in pool:
                    if significant_only and float(br["p"]) >= 0.05:
                        continue
                    k = (_pair_key(br["g1"], br["g2"]), str(br.get("run_id", "")))
                    if k in seen:
                        continue
                    seen.add(k)
                    existing.append({
                        "id": f"brk_{time.time_ns() % 10**8:08d}",
                        "g1": br["g1"],
                        "g2": br["g2"],
                        "source": "verified",
                        "p": float(br["p"]),
                        "label": "",
                        "run_id": str(br.get("run_id", "")),
                        "analysis_id": str(br.get("analysis_id", "")),
                        "method_id": str(br.get("method_id", "")),
                        "tier": None,
                        "y_offset": 0.0,
                        "visible": True,
                    })
                    added_verified += 1

            opts = dict(gp.options or {})
            opts["stat_annotations"] = existing
            opts["show_brackets"] = True
            if bracket_format:
                opts["bracket_format"] = bracket_format
            if bracket_line_style:
                opts["bracket_line_style"] = bracket_line_style
            if hide_ns is not None:
                opts["bracket_hide_ns"] = bool(hide_ns)
            gp.options = opts
            saved = self.db.save_graph(gp, expected_revision=expected_revision)
        except Exception as exc:
            self._audit(eff, "add_comparisons", "blocked", t0, target_type="graph", target_id=graph_id, summary=str(exc))
            raise
        self._audit(eff, "add_comparisons", "ok", t0, project_id=saved.project_id, target_type="graph", target_id=saved.graph_id, summary=f"+{added_verified} verified, +{added_manual} manual")
        out = saved.to_dict()
        out["added_verified"] = added_verified
        out["added_manual"] = added_manual
        return out

    def create_layout(
        self,
        name: str,
        panel_ids: list[str],
        *,
        project_id: str | None = None,
        grid: tuple[int, int] | list[int] = (2, 2),
        options: dict[str, Any] | None = None,
        layout_id: str = "",
        expected_revision: int | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        try:
            self._check_permission(eff, "edit_graphs")
            pid = self._resolve_default_project_id(project_id)
            spec = LayoutSpec(
                layout_id=layout_id,
                project_id=pid,
                name=name,
                grid=(int(grid[0]), int(grid[1])),
                panel_ids=[str(p or "") for p in panel_ids],
                options=dict(options or {}),
                is_stale=False,
            )
            saved = self.db.save_layout(spec, expected_revision=expected_revision)
        except Exception as exc:
            self._audit(eff, "create_layout", "blocked", t0, target_type="layout", target_id=layout_id, summary=str(exc))
            raise
        self._audit(eff, "create_layout", "ok", t0, project_id=pid, target_type="layout", target_id=saved.layout_id, summary=f"{saved.grid[0]}×{saved.grid[1]} ({len(saved.panel_ids)} panels, rev {saved.revision})")
        return saved.to_dict()

    def render_preview(
        self,
        *,
        graph_id: str | None = None,
        layout_id: str | None = None,
        dpi: int = 160,
        proofing: str = "none",
        actor: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        if graph_id:
            gp = self.db.get_graph(graph_id)
            tbl = self.db.get_table(gp.table_id)
            scols, srows = spreadsheet_to_structured(tbl)
            linked = self.db.get_latest_run(gp.analysis_id) if gp.analysis_id else None
            res_pool = [linked, *self._verified_results_for_table(gp.table_id, gp.project_id)]
            png_bytes, w, h, rep = render_graph_preview_png(
                gp.name,
                scols,
                srows,
                gp.graph_type,
                style=dict(gp.options or {}),
                verified_fit=extract_verified_fit(linked),
                stat_brackets=extract_stat_brackets_from_results(res_pool),
                dpi=int(dpi),
                proofing=proofing,
            )
            self._audit(eff, "render_preview", rep.status, t0, project_id=gp.project_id, target_type="graph", target_id=graph_id, summary=f"{w}×{h}px ({rep.status})", warnings=rep.warnings)
            return {
                "target_type": "graph",
                "target_id": graph_id,
                "mime_type": "image/png",
                "width_px": w,
                "height_px": h,
                "status": rep.status,
                "blocking_issues": rep.blocking_issues,
                "warnings": rep.warnings,
                "figure_audit": (rep.metadata or {}).get("figure_audit"),
                "png_base64": base64.b64encode(png_bytes).decode("ascii"),
            }
        if layout_id:
            lay = self.db.get_layout(layout_id)
            smap = self._build_panel_source_map(lay.project_id)
            panels = [smap.get(pid) if pid else None for pid in lay.panel_ids]
            lopts = dict(lay.options or {})
            png_bytes, w, h, blocking, warnings = render_layout_preview_png(
                lay.grid, panels, dpi=int(dpi), proofing=proofing,
                panel_case=str(lopts.get("panel_case", "auto")), layout_options=lopts,
            )
            st = "blocked" if blocking else ("warning" if warnings else "ready")
            self._audit(eff, "render_preview", st, t0, project_id=lay.project_id, target_type="layout", target_id=layout_id, summary=f"{w}×{h}px ({st})", warnings=warnings)
            return {
                "target_type": "layout",
                "target_id": layout_id,
                "mime_type": "image/png",
                "width_px": w,
                "height_px": h,
                "status": st,
                "blocking_issues": blocking,
                "warnings": warnings,
                "png_base64": base64.b64encode(png_bytes).decode("ascii"),
            }
        raise ValueError("Provide either 'graph_id' or 'layout_id'.")

    def list_presets(self, *, actor: str | None = None) -> dict[str, Any]:
        """Return S10.1 Scientific Style Engine presets metadata."""
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        presets = list_style_presets()
        self._audit(eff, "list_presets", "ok", t0, summary=f"{len(presets)} presets")
        return {"presets": presets}

    def audit_figure(
        self,
        *,
        graph_id: str | None = None,
        layout_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Run S10.3 Scientific Figure Audit on a saved graph or multi-panel layout."""
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        if graph_id:
            gp = self.db.get_graph(graph_id)
            tbl = self.db.get_table(gp.table_id)
            scols, srows = spreadsheet_to_structured(tbl)
            linked = self.db.get_latest_run(gp.analysis_id) if gp.analysis_id else None
            res_pool = [linked, *self._verified_results_for_table(gp.table_id, gp.project_id)]
            audit = audit_figure_quality(
                gp.name,
                scols,
                srows,
                gp.graph_type,
                style=dict(gp.options or {}),
                verified_fit=extract_verified_fit(linked),
                stat_brackets=extract_stat_brackets_from_results(res_pool),
            )
            audit["target_type"] = "graph"
            audit["target_id"] = graph_id
            self._audit(eff, "audit_figure", audit["overall_status"], t0, project_id=gp.project_id, target_type="graph", target_id=graph_id, summary=f"QC={audit['overall_status']} preset={audit['preset']}")
            return audit
        if layout_id:
            lay = self.db.get_layout(layout_id)
            smap = self._build_panel_source_map(lay.project_id)
            panels = [smap.get(pid) if pid else None for pid in lay.panel_ids]
            lopts = dict(lay.options or {})
            audit = audit_layout_quality(
                lay.grid, panels, panel_case=str(lopts.get("panel_case", "auto")), layout_options=lopts
            )
            audit["target_type"] = "layout"
            audit["target_id"] = layout_id
            self._audit(eff, "audit_figure", audit["overall_status"], t0, project_id=lay.project_id, target_type="layout", target_id=layout_id, summary=f"QC={audit['overall_status']}")
            return audit
        raise ValueError("Provide either 'graph_id' or 'layout_id'.")

    def export_figure(
        self,
        output_path: str,
        fmt: str = "pdf",
        *,
        graph_id: str | None = None,
        layout_id: str | None = None,
        dpi: int | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        try:
            self._check_permission(eff, "export_figures")
            if graph_id:
                gp = self.db.get_graph(graph_id)
                if gp.is_stale:
                    raise ExportBlockedError(f"Graph '{graph_id}' is STALE — re-run linked analysis before export.")
                linked = self.db.get_latest_run(gp.analysis_id) if gp.analysis_id else None
                if linked and linked.status != "ok":
                    raise ExportBlockedError(f"Graph '{graph_id}' linked analysis is in ERROR state.")
                tbl = self.db.get_table(gp.table_id)
                scols, srows = spreadsheet_to_structured(tbl)
                res_pool = [linked, *self._verified_results_for_table(gp.table_id, gp.project_id)]
                rep = export_plot_figure(
                    output_path,
                    fmt,
                    gp.name,
                    scols,
                    srows,
                    gp.graph_type,
                    style=dict(gp.options or {}),
                    verified_fit=extract_verified_fit(linked),
                    stat_brackets=extract_stat_brackets_from_results(res_pool),
                    dpi=dpi,
                )
                if not rep.is_exportable:
                    raise ExportBlockedError(" | ".join(rep.blocking_issues))
                out = {
                    "target_type": "graph",
                    "target_id": graph_id,
                    "output_path": str(Path(output_path).resolve()),
                    "format": fmt.lower(),
                    "status": rep.status,
                    "warnings": rep.warnings,
                    "export_verification": (rep.metadata or {}).get("export_verification"),
                    "figure_audit": (rep.metadata or {}).get("figure_audit"),
                }
                self._audit(eff, "export_figure", "ok", t0, project_id=gp.project_id, target_type="graph", target_id=graph_id, summary=f"{fmt.upper()} -> {Path(output_path).name}", warnings=rep.warnings)
                return out
            if layout_id:
                lay = self.db.get_layout(layout_id)
                if lay.is_stale:
                    raise ExportBlockedError(f"Layout '{layout_id}' is STALE — update/re-run referenced analyses first.")
                smap = self._build_panel_source_map(lay.project_id)
                panels = [smap.get(pid) if pid else None for pid in lay.panel_ids]
                lopts = dict(lay.options or {})
                out = export_layout_figure(
                    output_path,
                    fmt,
                    lay.grid,
                    panels,
                    dpi=dpi,
                    panel_case=str(lopts.get("panel_case", "auto")),
                    layout_options=lopts,
                )
                out["target_type"] = "layout"
                out["target_id"] = layout_id
                self._audit(eff, "export_figure", "ok", t0, project_id=lay.project_id, target_type="layout", target_id=layout_id, summary=f"{fmt.upper()} -> {Path(output_path).name}", warnings=out.get("warnings"))
                return out
            raise ValueError("Provide either 'graph_id' or 'layout_id'.")
        except Exception as exc:
            self._audit(eff, "export_figure", "blocked", t0, target_type="layout" if layout_id else "graph", target_id=layout_id or graph_id or "", summary=str(exc))
            raise

    def audit_analysis(self, analysis_id: str, *, actor: str | None = None) -> dict[str, Any]:
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        self._check_permission(eff, "read_datasets")
        spec, is_stale, latest_run_id = self.db.get_analysis_spec(analysis_id)
        tbl = self.db.get_table(spec.table_id)
        res = self.db.get_latest_run(analysis_id)
        snaps = self.db.list_snapshots(spec.table_id)
        prior_hyp = self.db.count_distinct_hypothesis_methods_on_revision(tbl.table_id, tbl.revision)
        runs = self.db.list_analysis_runs(analysis_id, limit=15)

        sha_matches = False
        if res is not None:
            excl_set = {(int(r), int(c)) for r, c in tbl.excluded_cells}
            if excl_set:
                masked = [[None if (r, c) in excl_set else v for c, v in enumerate(row)] for r, row in enumerate(tbl.rows)]
                cur_sha = canonical_table_sha256(tbl.columns, masked)
            else:
                cur_sha = tbl.data_sha256
            sha_matches = (res.input_sha256 == cur_sha) or bool(res.provenance.get("selection_bounds"))

        reproducible = bool(res is not None and res.status == "ok" and not is_stale and sha_matches)
        self._audit(eff, "audit_analysis", "ok" if reproducible else "warning", t0, project_id=spec.project_id, target_type="analysis", target_id=analysis_id, summary=f"reproducible={reproducible}")
        return {
            "analysis_id": analysis_id,
            "latest_run_id": latest_run_id,
            "reproducible": reproducible,
            "is_stale": is_stale,
            "table_revision": tbl.revision,
            "table_sha256": tbl.data_sha256,
            "run_table_revision": res.table_revision if res else None,
            "run_input_sha256": res.input_sha256 if res else None,
            "sha_matches_current": sha_matches,
            "engine_id": res.engine_id if res else spec.engine_id,
            "engine_version": res.engine_version if res else "",
            "package_versions": res.package_versions if res else {},
            "validated_status": res.validated_status if res else "unvalidated",
            "has_immutable_snapshot": len(snaps) >= 1,
            "distinct_methods_on_revision": prior_hyp,
            "run_history": runs,
            "warnings": res.warnings if res else [],
            "methods_text_en": res.methods_text_en if res else "",
            "methods_text_ru": res.methods_text_ru if res else "",
        }

    def open_in_gui(
        self,
        target_type: str,
        target_id: str = "",
        *,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Queue a navigation request picked up automatically by any open BioStat Studio GUI window."""
        t0 = time.perf_counter()
        eff = self._resolve_actor(actor)
        req_id = self.db.enqueue_gui_navigation(target_type, target_id, requested_by=eff)
        summary_txt = f"Queued {target_type}:{target_id}" if target_id else f"Queued {target_type}"
        self._audit(eff, "open_in_gui", "ok", t0, target_type=target_type, target_id=target_id, summary=summary_txt)
        return {
            "req_id": req_id,
            "target_type": target_type,
            "target_id": target_id,
            "db_path": str(self.db.db_path),
            "note": "Any open BioStat Studio window connected to this SQLite database will navigate automatically within ~1.5s.",
        }
