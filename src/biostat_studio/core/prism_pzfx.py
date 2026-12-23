"""Read-only importer for GraphPad Prism XML projects (.pzfx).

Guarantees:
- Never modifies the source `.pzfx` file.
- Empty `<d/>` cells stay `None` — NEVER `0`.
- Excluded Prism cells (`Excluded="1"`) are RETAINED as raw values AND returned
  in `excluded_cells` (`[[row_idx, col_idx], ...]`) so analysis keeps them flagged
  as excluded until an explicit user decision (zero silent outlier removal).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from biostat_studio.core.io_tabular import parse_cell_value
from biostat_studio.core.models import ColumnMeta, ColumnRole, TableType

_PRISM_TYPE_MAP = {
    "XY": TableType.XY,
    "OneWay": TableType.COLUMN,
    "TwoWay": TableType.GROUPED,
    "Nested": TableType.NESTED,
    "Contingency": TableType.GROUPED,
    "Survival": TableType.XY,
    "PartsOfWhole": TableType.COLUMN,
    "MultipleVariables": TableType.MULTIVARIABLE,
}


@dataclass
class PrismImportedTable:
    title: str
    table_type: TableType
    columns: list[ColumnMeta]
    rows: list[list[Any]]
    note: str
    excluded_cells: list[list[int]]  # [[row, col], ...] zero-indexed in returned table


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _child_by_name(elem: ET.Element, name: str) -> ET.Element | None:
    for ch in elem:
        if _strip_ns(ch.tag) == name:
            return ch
    return None


def _children_by_name(elem: ET.Element, name: str) -> list[ET.Element]:
    return [ch for ch in elem if _strip_ns(ch.tag) == name]


def import_prism_pzfx(path: str | Path) -> list[PrismImportedTable]:
    """Parse all data tables inside a GraphPad Prism `.pzfx` XML file."""
    p = Path(path)
    tree = ET.parse(p)
    root = tree.getroot()
    results: list[PrismImportedTable] = []

    for tbl in _children_by_name(root, "Table"):
        ttype_raw = tbl.attrib.get("TableType", "OneWay")
        ttype = _PRISM_TYPE_MAP.get(ttype_raw, TableType.COLUMN)
        title_el = _child_by_name(tbl, "Title")
        title = (title_el.text or "").strip() if title_el is not None else tbl.attrib.get("ID", "Prism Table")

        cols: list[ColumnMeta] = []
        col_series: list[list[Any]] = []
        excluded_cells: list[list[int]] = []

        # Optional row titles
        rt_el = _child_by_name(tbl, "RowTitlesColumn")
        if rt_el is not None:
            rt_sub = _child_by_name(rt_el, "Subcolumn")
            if rt_sub is not None:
                vals = [(d.text.strip() if d.text and d.text.strip() else None) for d in _children_by_name(rt_sub, "d")]
                if any(v is not None for v in vals):
                    cols.append(ColumnMeta(name="RowTitle", role=ColumnRole.LABEL))
                    col_series.append(vals)

        # Optional X column
        xc_el = _child_by_name(tbl, "XColumn")
        if xc_el is not None:
            xt_el = _child_by_name(xc_el, "Title")
            x_name = (xt_el.text or "").strip() if xt_el is not None else "X"
            x_subs = _children_by_name(xc_el, "Subcolumn")
            if x_subs:
                c_idx = len(cols)
                vals: list[Any] = []
                for r_idx, d in enumerate(_children_by_name(x_subs[0], "d")):
                    if d.attrib.get("Excluded", "0") == "1":
                        excluded_cells.append([r_idx, c_idx])
                    vals.append(parse_cell_value(d.text))
                if any(v is not None for v in vals):
                    cols.append(ColumnMeta(name=x_name or "X", role=ColumnRole.TIME_OR_DOSE))
                    col_series.append(vals)

        # Y columns (subcolumns keep group_header for replicates/nested)
        for yc in _children_by_name(tbl, "YColumn"):
            yt_el = _child_by_name(yc, "Title")
            y_title = (yt_el.text or "").strip() if yt_el is not None else f"Col_{len(cols) + 1}"
            subcols = _children_by_name(yc, "Subcolumn")
            if len(subcols) <= 1:
                c_idx = len(cols)
                sc = subcols[0] if subcols else None
                vals = []
                if sc is not None:
                    for r_idx, d in enumerate(_children_by_name(sc, "d")):
                        if d.attrib.get("Excluded", "0") == "1":
                            excluded_cells.append([r_idx, c_idx])
                        vals.append(parse_cell_value(d.text))
                cols.append(ColumnMeta(name=y_title, role=ColumnRole.VALUE))
                col_series.append(vals)
            else:
                for s_idx, sc in enumerate(subcols):
                    c_idx = len(cols)
                    vals = []
                    for r_idx, d in enumerate(_children_by_name(sc, "d")):
                        if d.attrib.get("Excluded", "0") == "1":
                            excluded_cells.append([r_idx, c_idx])
                        vals.append(parse_cell_value(d.text))
                    cols.append(
                        ColumnMeta(
                            name=f"{y_title}_{s_idx + 1}",
                            role=ColumnRole.VALUE,
                            group_header=y_title,
                        )
                    )
                    col_series.append(vals)

        if not cols:
            continue
        max_len = max((len(s) for s in col_series), default=0)
        rows = [
            [s[r] if r < len(s) else None for s in col_series]
            for r in range(max_len)
        ]
        note = f"Imported read-only from {p.name} (Prism TableType={ttype_raw})."
        if excluded_cells:
            note += (
                f" NOTE: {len(excluded_cells)} cell(s) marked Excluded in Prism are RETAINED "
                f"in raw storage and FLAGGED as excluded pending explicit user review."
            )
        results.append(
            PrismImportedTable(
                title=title or p.stem,
                table_type=ttype,
                columns=cols,
                rows=rows,
                note=note,
                excluded_cells=excluded_cells,
            )
        )

    return results
