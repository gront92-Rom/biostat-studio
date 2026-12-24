"""Tabular I/O: Excel clipboard TSV, CSV/TSV/XLSX import-export, transpose.

Strict invariant: blank/missing tokens become ``None`` — NEVER ``0``.
Actual numeric ``0`` is always preserved.
"""

from __future__ import annotations

import csv
import io
import math
import re
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook

from biostat_studio.core.models import ColumnMeta, ColumnRole, TableType

MISSING_TOKENS = frozenset(
    {"", "-", "–", "—", "na", "n/a", "nan", "null", "none", "nd", "n.d.", "#n/a", "#value!", "#div/0!"}
)


def parse_cell_value(raw: Any, decimal_separator: str = ".") -> Any:
    """Parse a raw input value while strictly keeping missing != 0."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return str(raw)
    if isinstance(raw, (int, float)):
        if isinstance(raw, float) and (math.isnan(raw) or math.isinf(raw)):
            return None
        return raw

    text = str(raw).strip()
    if text.lower() in MISSING_TOKENS:
        return None

    candidate = text
    if decimal_separator == "," and "," in text and "." not in text:
        candidate = text.replace(",", ".")

    # Preserve exact int if no decimal/exponent marker
    try:
        if any(ch in candidate for ch in (".", "e", "E")):
            val = float(candidate)
            if math.isnan(val) or math.isinf(val):
                return None
            return val
        return int(candidate)
    except ValueError:
        # Keep non-numeric IDs/labels untouched (e.g. "M1", "Cell_03", "WT")
        return text


def format_cell_for_display(val: Any) -> str:
    """Display formatter: None -> '', 0 -> '0', float keeps clean precision."""
    if val is None:
        return ""
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return ""
        return f"{val:.10g}"
    return str(val)


def format_cell_for_clipboard(val: Any) -> str:
    """Clipboard serializer for Excel: None -> '', never 'None' or 'NaN'."""
    if val is None:
        return ""
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return ""
        return repr(val)
    return str(val)


_DECIMAL_COMMA_RE = re.compile(r"^[+-]?\d+,\d{1,6}$")


def detect_decimal_comma_tokens(text: str) -> int:
    """Count tokens shaped like European decimal commas (e.g. '1,28').

    Advisory helper only — BioStat Studio NEVER silently guesses locale if ambiguous.
    """
    if not text:
        return 0
    hits = 0
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        for cell in line.split("\t"):
            tok = cell.strip()
            if _DECIMAL_COMMA_RE.match(tok):
                hits += 1
    return hits


def looks_like_header_row(matrix: list[list[Any]]) -> bool:
    """Return True if row 0 is predominantly text labels and row 1+ transitions to numbers."""
    if len(matrix) < 2:
        return False
    r0 = [v for v in matrix[0] if v is not None]
    r1 = [v for v in matrix[1] if v is not None]
    if not r0 or not r1:
        return False
    r0_str = sum(1 for v in r0 if isinstance(v, str))
    r1_num = sum(1 for v in r1 if isinstance(v, (int, float)))
    if (r0_str / len(r0) < 0.7) or (r1_num < 1):
        return False
    # Require at least one column transitioning from string header -> numeric data
    # so long-format tables (e.g. ["P1","Reservoir","Roof",24.5]) are not misflagged.
    width = min(len(matrix[0]), len(matrix[1]))
    transitions = sum(
        1
        for c in range(width)
        if isinstance(matrix[0][c], str) and isinstance(matrix[1][c], (int, float))
    )
    return transitions >= 1


def parse_clipboard_tsv(text: str, decimal_separator: str = ".") -> list[list[Any]]:
    """Parse Excel/Prism tab-separated clipboard text safely.

    - Supports quoted multiline cells (standard Excel dialect).
    - Preserves internal empty cells and internal empty rows.
    - Strips only trailing empty line caused by Excel's final newline.
    """
    if not text:
        return []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.endswith("\n"):
        normalized = normalized[:-1]
    if not normalized:
        return []

    reader = csv.reader(io.StringIO(normalized), delimiter="\t")
    rows: list[list[Any]] = []
    max_cols = 0
    for rec in reader:
        parsed = [parse_cell_value(cell, decimal_separator=decimal_separator) for cell in rec]
        max_cols = max(max_cols, len(parsed))
        rows.append(parsed)

    # Pad ragged rows to a clean rectangle with None (missing, never 0)
    for r in rows:
        if len(r) < max_cols:
            r.extend([None] * (max_cols - len(r)))
    return rows


def serialize_clipboard_tsv(matrix: list[list[Any]]) -> str:
    """Serialize a 2D slice into Excel-friendly TSV."""
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter="\t", lineterminator="\n")
    for row in matrix:
        writer.writerow([format_cell_for_clipboard(v) for v in row])
    return buf.getvalue().rstrip("\n")


def _build_columns(headers: list[Any]) -> list[ColumnMeta]:
    cols: list[ColumnMeta] = []
    seen: dict[str, int] = {}
    for idx, h in enumerate(headers):
        base = str(h).strip() if h is not None and str(h).strip() != "" else f"Col_{idx + 1}"
        count = seen.get(base, 0)
        seen[base] = count + 1
        name = base if count == 0 else f"{base}_{count + 1}"
        cols.append(ColumnMeta(name=name, role=ColumnRole.VALUE))
    return cols


def infer_column_roles(
    headers: list[str],
    rows: list[list[Any]],
    table_type: TableType | None = None,
    prev_cols: list[ColumnMeta] | None = None,
) -> list[ColumnRole]:
    """Infer sensible roles for pasted/imported columns while keeping numeric data as VALUE."""
    subj_kw = ("animal", "mouse", "mice", "rat", "donor", "patient", "heart", "subject", "subj")
    subunit_kw = ("cell", "roi", "fov", "fiber", "slice", "myocyte", "subunit")
    label_exact = frozenset({"rowtitle", "row_id", "label", "sample", "id", "name"})
    x_kw = ("time", "dose", "conc", "log10", "log_", "sec", "min", "ms", "hz", "day", "week", "age")
    y_kw = (
        "fov", "cell", "roi", "resp", "value", "strain", "amp", "fret", "ratio",
        "sparks", "density", "trace", "ctrl", "control", "treat", "drug", "wt", "ko", "iso",
    )

    roles: list[ColumnRole] = []
    group_assigned = False
    numeric_col_count = 0
    for j in range(len(headers)):
        jvals = [r[j] for r in rows if j < len(r) and r[j] is not None]
        if not jvals:
            continue
        jn_str = sum(1 for v in jvals if isinstance(v, str))
        jn_num = sum(1 for v in jvals if isinstance(v, (int, float)))
        if jn_num >= jn_str and jn_num > 0:
            numeric_col_count += 1

    for i, raw_h in enumerate(headers):
        h = str(raw_h or "").strip().lower()
        vals = [r[i] for r in rows if i < len(r) and r[i] is not None]
        if not vals:
            if prev_cols and i < len(prev_cols):
                roles.append(prev_cols[i].role)
            elif i == 0 and table_type == TableType.XY:
                roles.append(ColumnRole.TIME_OR_DOSE)
            else:
                roles.append(ColumnRole.VALUE)
            continue

        n_str = sum(1 for v in vals if isinstance(v, str))
        n_num = sum(1 for v in vals if isinstance(v, (int, float)))
        if n_str > n_num:
            str_vals = [str(v).strip().lower() for v in vals if isinstance(v, str) and str(v).strip()]
            if any(k in h for k in subj_kw):
                roles.append(ColumnRole.SUBJECT)
            elif any(k in h for k in subunit_kw):
                roles.append(ColumnRole.SUBUNIT)
            elif i == 0 and str_vals and all(s.startswith(("fov", "cell", "roi")) for s in str_vals):
                roles.append(ColumnRole.SUBUNIT)
            elif i == 0 and str_vals and all(s.startswith(("patient", "donor", "mouse", "animal")) for s in str_vals):
                roles.append(ColumnRole.SUBJECT)
            elif (
                h in label_exact
                or (
                    i == 0
                    and h in ("", "col_1", "row_label")
                    and numeric_col_count >= 1
                    and len({str(v) for v in vals}) == len(vals)
                )
                or (len({str(v) for v in vals}) == len(vals) and len(vals) >= 3 and numeric_col_count >= 2)
                or (len({str(v) for v in vals}) == len(vals) and len(vals) >= 4)
            ):
                roles.append(ColumnRole.LABEL)
            else:
                if not group_assigned:
                    roles.append(ColumnRole.GROUP)
                    group_assigned = True
                else:
                    roles.append(ColumnRole.FACTOR)
        else:
            if any(k in h for k in ("offset", "exposure")):
                roles.append(ColumnRole.OFFSET)
            elif i == 0 and not any(k in h for k in y_kw) and (any(k in h for k in x_kw) or table_type == TableType.XY):
                roles.append(ColumnRole.TIME_OR_DOSE)
            else:
                roles.append(ColumnRole.VALUE)
    return roles


def import_tabular_file(
    path: str | Path,
    has_header: bool = True,
    sheet_name: str | None = None,
    decimal_separator: str = ".",
) -> tuple[list[ColumnMeta], list[list[Any]]]:
    """Import CSV, TSV, or XLSX while strictly preserving blanks as None."""
    p = Path(path)
    ext = p.suffix.lower()

    if ext in (".xlsx", ".xlsm"):
        wb = load_workbook(filename=p, read_only=True, data_only=True)
        try:
            ws = wb[sheet_name] if sheet_name else wb.active
            raw_rows = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
        if not raw_rows:
            return [], []
        if has_header:
            columns = _build_columns(raw_rows[0])
            body = raw_rows[1:]
        else:
            max_c = max(len(r) for r in raw_rows)
            columns = _build_columns([f"Col_{i + 1}" for i in range(max_c)])
            body = raw_rows
        n_cols = len(columns)
        rows = [
            [parse_cell_value(r[c], decimal_separator) if c < len(r) else None for c in range(n_cols)]
            for r in body
        ]
        if has_header and rows:
            for col_meta, role in zip(columns, infer_column_roles([c.name for c in columns], rows)):
                col_meta.role = role
        return columns, rows

    if ext in (".csv", ".tsv", ".txt"):
        delimiter = "\t" if ext == ".tsv" else None
        raw_text = p.read_text(encoding="utf-8-sig")
        if delimiter is None:
            try:
                sample = raw_text[:4096]
                dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
                delimiter = dialect.delimiter
            except csv.Error:
                delimiter = ","
        reader = csv.reader(io.StringIO(raw_text), delimiter=delimiter)
        raw_rows = list(reader)
        if not raw_rows:
            return [], []
        if has_header:
            columns = _build_columns(raw_rows[0])
            body = raw_rows[1:]
        else:
            max_c = max(len(r) for r in raw_rows)
            columns = _build_columns([f"Col_{i + 1}" for i in range(max_c)])
            body = raw_rows
        n_cols = len(columns)
        rows = [
            [parse_cell_value(r[c], decimal_separator) if c < len(r) else None for c in range(n_cols)]
            for r in body
        ]
        if has_header and rows:
            for col_meta, role in zip(columns, infer_column_roles([c.name for c in columns], rows)):
                col_meta.role = role
        return columns, rows

    raise ValueError(f"Unsupported tabular format: {ext}. Expected CSV, TSV, TXT, or XLSX.")


def export_tabular_file(
    path: str | Path,
    columns: list[ColumnMeta],
    rows: list[list[Any]],
) -> Path:
    """Export table to CSV, TSV, or XLSX without converting missing cells to zero."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = p.suffix.lower()

    headers = [c.name for c in columns]

    if ext == ".xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "Data"
        ws.append(headers)
        for row in rows:
            ws.append([None if v is None else v for v in row])
        wb.save(p)
        return p

    delimiter = "\t" if ext == ".tsv" else ","
    with p.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, delimiter=delimiter)
        writer.writerow(headers)
        for row in rows:
            writer.writerow(["" if v is None else v for v in row])
    return p


def transpose_matrix(
    columns: list[ColumnMeta],
    rows: list[list[Any]],
) -> tuple[list[ColumnMeta], list[list[Any]]]:
    """Transpose a table cleanly while turning original column names into col 0."""
    if not columns:
        return [], []
    col_names = [c.name for c in columns]
    new_n_cols = len(rows) + 1
    new_cols = [ColumnMeta(name="Variable", role=ColumnRole.LABEL)]
    for r_idx in range(len(rows)):
        first = rows[r_idx][0] if rows[r_idx] else None
        header = str(first).strip() if first is not None and str(first).strip() != "" else f"Row_{r_idx + 1}"
        new_cols.append(ColumnMeta(name=header, role=ColumnRole.VALUE))
    # Deduplicate headers
    seen: dict[str, int] = {}
    for c in new_cols:
        cnt = seen.get(c.name, 0)
        seen[c.name] = cnt + 1
        if cnt > 0:
            c.name = f"{c.name}_{cnt + 1}"

    new_rows: list[list[Any]] = []
    for c_idx, cname in enumerate(col_names):
        tr_row: list[Any] = [cname]
        for r_idx in range(len(rows)):
            tr_row.append(rows[r_idx][c_idx] if c_idx < len(rows[r_idx]) else None)
        while len(tr_row) < new_n_cols:
            tr_row.append(None)
        new_rows.append(tr_row)
    return new_cols, new_rows
