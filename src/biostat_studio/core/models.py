"""Domain models and strict architectural exceptions for BioStat Studio."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class BioStatError(Exception):
    """Base error for BioStat Studio invariants."""


class ImmutableSnapshotError(BioStatError):
    """Raised when code attempts to overwrite or delete an immutable raw snapshot."""


class ExportBlockedError(BioStatError):
    """Raised when attempting publication export on stale, errored, or unvalidated output."""


class SilentFallbackForbiddenError(BioStatError):
    """Raised when an unavailable engine or method would otherwise fall back silently."""


class AggregationForbiddenError(BioStatError):
    """Raised when duplicate within-subject observations would be silently aggregated."""


class PermissionDeniedError(BioStatError):
    """Raised when an agent or caller lacks permission for a requested operation."""


class RevisionConflictError(BioStatError):
    """Raised on optimistic locking mismatch (expected_revision != stored revision)."""


class ScientificGuardError(BioStatError):
    """Raised when an operation violates a mandatory scientific integrity guard."""


class TableType(str, Enum):
    COLUMN = "column"
    XY = "xy"
    GROUPED = "grouped"
    NESTED = "nested"
    REPEATED_MEASURES = "repeated_measures"
    MULTIVARIABLE = "multivariable"


TABLE_TYPE_LABELS: dict[TableType, tuple[str, str]] = {
    TableType.COLUMN: ("Column", "Comparison of independent groups"),
    TableType.XY: ("XY", "Kinetics, correlation, dose-response"),
    TableType.GROUPED: ("Grouped", "Two-way / multi-factor (e.g. genotype × treatment)"),
    TableType.NESTED: ("Nested", "Donors / animals / hearts → cells / measurements"),
    TableType.REPEATED_MEASURES: ("Repeated measures", "Repeated treatments on the same cell/animal"),
    TableType.MULTIVARIABLE: ("Multivariable", "Regression, PCA, correlation matrices"),
}


class ColumnRole(str, Enum):
    VALUE = "value"
    GROUP = "group"
    FACTOR = "factor"
    SUBJECT = "subject"      # biological unit: Donor / Animal / Heart / Patient
    SUBUNIT = "subunit"      # nested unit: Cell / ROI / Fiber
    TIME_OR_DOSE = "time_or_dose"
    OFFSET = "offset"        # exposure offset for count models (e.g. area * duration)
    COVARIATE = "covariate"
    LABEL = "label"


COLUMN_ROLE_LABELS: dict[ColumnRole, str] = {
    ColumnRole.VALUE: "Value (Y)",
    ColumnRole.GROUP: "Group",
    ColumnRole.FACTOR: "Factor",
    ColumnRole.SUBJECT: "Biological unit (Animal/Donor/Patient)",
    ColumnRole.SUBUNIT: "Subunit (Cell/ROI)",
    ColumnRole.TIME_OR_DOSE: "X / Time / Dose",
    ColumnRole.OFFSET: "Exposure offset",
    ColumnRole.COVARIATE: "Covariate",
    ColumnRole.LABEL: "Row label",
}


class ViewMode(str, Enum):
    SPREADSHEET = "spreadsheet"
    STRUCTURED = "structured"


@dataclass
class ColumnMeta:
    name: str
    role: ColumnRole = ColumnRole.VALUE
    group_header: str = ""
    subgroup_header: str = ""
    unit_level: str = ""  # e.g., "animal", "cell", "patient"
    dtype_hint: str = "auto"  # "auto" | "numeric" | "text"

    def __post_init__(self) -> None:
        if not isinstance(self.role, ColumnRole):
            self.role = ColumnRole(self.role)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "role": self.role.value,
            "group_header": self.group_header,
            "subgroup_header": self.subgroup_header,
            "unit_level": self.unit_level,
            "dtype_hint": self.dtype_hint,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ColumnMeta:
        return cls(
            name=str(d["name"]),
            role=ColumnRole(d.get("role", ColumnRole.VALUE.value)),
            group_header=str(d.get("group_header", "")),
            subgroup_header=str(d.get("subgroup_header", "")),
            unit_level=str(d.get("unit_level", "")),
            dtype_hint=str(d.get("dtype_hint", "auto")),
        )

    @property
    def display_header(self) -> str:
        parts = [p for p in (self.group_header.strip(), self.subgroup_header.strip(), self.name.strip()) if p]
        # Avoid repeating identical label across levels
        dedup: list[str] = []
        for p in parts:
            if not dedup or dedup[-1] != p:
                dedup.append(p)
        return " | ".join(dedup) if dedup else self.name


@dataclass
class TableData:
    table_id: str
    project_id: str
    name: str
    table_type: TableType
    columns: list[ColumnMeta]
    rows: list[list[Any]]  # Each cell is None (missing), float, int, or str — NEVER silently coerce blank to 0
    revision: int = 1
    data_sha256: str = ""
    notes: str = ""
    source_view: ViewMode = ViewMode.SPREADSHEET
    # Optional metadata mapping wide columns -> structured factors
    factor_names: list[str] = field(default_factory=list)
    # Cells flagged as excluded (e.g. Prism Excluded="1"): raw value ALWAYS retained;
    # excluded from analysis ONLY explicitly with provenance warning.
    excluded_cells: list[list[int]] = field(default_factory=list)

    @property
    def row_count(self) -> int:
        return len(self.rows)

    @property
    def col_count(self) -> int:
        return len(self.columns)


@dataclass
class AnalysisSpec:
    analysis_id: str
    project_id: str
    table_id: str
    name: str
    method_id: str
    engine_id: str
    role_mapping: dict[str, Any]
    options: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "analysis_id": self.analysis_id,
            "project_id": self.project_id,
            "table_id": self.table_id,
            "name": self.name,
            "method_id": self.method_id,
            "engine_id": self.engine_id,
            "role_mapping": self.role_mapping,
            "options": self.options,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AnalysisSpec:
        return cls(
            analysis_id=d["analysis_id"],
            project_id=d["project_id"],
            table_id=d["table_id"],
            name=d["name"],
            method_id=d["method_id"],
            engine_id=d["engine_id"],
            role_mapping=dict(d.get("role_mapping", {})),
            options=dict(d.get("options", {})),
        )


@dataclass
class AnalysisResult:
    run_id: str
    analysis_id: str
    table_id: str
    table_revision: int
    input_sha256: str
    status: str  # "ok" | "error"
    engine_id: str
    engine_version: str
    method_id: str
    timestamp_utc: str
    duration_ms: float
    error_code: str = ""
    error_message: str = ""
    package_versions: dict[str, str] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    summary_tables: list[dict[str, Any]] = field(default_factory=list)
    assumptions: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)
    generated_script_lang: str = ""
    generated_script: str = ""
    methods_text_ru: str = ""
    methods_text_en: str = ""
    is_stale: bool = False
    validated_status: str = "unvalidated"  # "unvalidated" | "reference_checked" | "prism_checked"

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "analysis_id": self.analysis_id,
            "table_id": self.table_id,
            "table_revision": self.table_revision,
            "input_sha256": self.input_sha256,
            "status": self.status,
            "engine_id": self.engine_id,
            "engine_version": self.engine_version,
            "method_id": self.method_id,
            "timestamp_utc": self.timestamp_utc,
            "duration_ms": self.duration_ms,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "package_versions": self.package_versions,
            "metrics": self.metrics,
            "summary_tables": self.summary_tables,
            "assumptions": self.assumptions,
            "warnings": self.warnings,
            "provenance": self.provenance,
            "generated_script_lang": self.generated_script_lang,
            "generated_script": self.generated_script,
            "methods_text_ru": self.methods_text_ru,
            "methods_text_en": self.methods_text_en,
            "is_stale": self.is_stale,
            "validated_status": self.validated_status,
        }


@dataclass
class GraphSpec:
    graph_id: str
    project_id: str
    table_id: str
    analysis_id: str | None
    name: str
    graph_type: str  # "superplot" | "grouped_scatter" | "paired" | "xy" | "xy_line" | "bar_points" | "distribution"
    options: dict[str, Any] = field(default_factory=dict)
    is_stale: bool = False
    revision: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "graph_id": self.graph_id,
            "project_id": self.project_id,
            "table_id": self.table_id,
            "analysis_id": self.analysis_id,
            "name": self.name,
            "graph_type": self.graph_type,
            "options": dict(self.options),
            "is_stale": bool(self.is_stale),
            "revision": int(self.revision),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GraphSpec:
        return cls(
            graph_id=str(d.get("graph_id", "")),
            project_id=str(d["project_id"]),
            table_id=str(d["table_id"]),
            analysis_id=d.get("analysis_id") or None,
            name=str(d["name"]),
            graph_type=str(d["graph_type"]),
            options=dict(d.get("options", {})),
            is_stale=bool(d.get("is_stale", False)),
            revision=int(d.get("revision", 1)),
        )


@dataclass
class LayoutSpec:
    layout_id: str
    project_id: str
    name: str
    grid: tuple[int, int] = (2, 2)
    panel_ids: list[str] = field(default_factory=list)  # e.g. ["graph:grp_xxx", "tbl_yyy", ""]
    options: dict[str, Any] = field(default_factory=dict)
    revision: int = 1
    is_stale: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "layout_id": self.layout_id,
            "project_id": self.project_id,
            "name": self.name,
            "grid": [int(self.grid[0]), int(self.grid[1])],
            "panel_ids": list(self.panel_ids),
            "options": dict(self.options),
            "revision": int(self.revision),
            "is_stale": bool(self.is_stale),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LayoutSpec:
        g = d.get("grid", (2, 2))
        return cls(
            layout_id=str(d.get("layout_id", "")),
            project_id=str(d["project_id"]),
            name=str(d["name"]),
            grid=(int(g[0]), int(g[1])),
            panel_ids=[str(x or "") for x in d.get("panel_ids", [])],
            options=dict(d.get("options", {})),
            revision=int(d.get("revision", 1)),
            is_stale=bool(d.get("is_stale", False)),
        )


@dataclass
class AgentPermissions:
    read_datasets: bool = True
    run_analysis: bool = True
    edit_graphs: bool = True
    export_figures: bool = True
    modify_original_datasets: bool = False

    def to_dict(self) -> dict[str, bool]:
        return {
            "read_datasets": bool(self.read_datasets),
            "run_analysis": bool(self.run_analysis),
            "edit_graphs": bool(self.edit_graphs),
            "export_figures": bool(self.export_figures),
            "modify_original_datasets": bool(self.modify_original_datasets),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> AgentPermissions:
        return cls(
            read_datasets=bool(d.get("read_datasets", True)),
            run_analysis=bool(d.get("run_analysis", True)),
            edit_graphs=bool(d.get("edit_graphs", True)),
            export_figures=bool(d.get("export_figures", True)),
            modify_original_datasets=bool(d.get("modify_original_datasets", False)),
        )


@dataclass
class PseudoreplicationReport:
    is_detected: bool
    subject_col: str | None
    subunit_col: str | None
    n_observations: int
    n_units: int
    min_obs_per_unit: int
    median_obs_per_unit: float
    max_obs_per_unit: int
    message: str
