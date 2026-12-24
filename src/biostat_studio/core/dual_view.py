"""Lossless dual representation: Spreadsheet (wide) <-> Structured (long).

Guarantees:
- Never drops Animal / Donor / Patient / Cell IDs.
- Never silently converts missing cells into 0.
- Never silently aggregates duplicate biological/technical replicates.
"""

from __future__ import annotations

import statistics
from collections import Counter
from typing import Any

from biostat_studio.core.models import (
    ColumnMeta,
    ColumnRole,
    PseudoreplicationReport,
    TableData,
)


def spreadsheet_to_structured(
    table: TableData,
    drop_missing_values: bool = False,
    drop_empty_value_cols: bool = True,
) -> tuple[list[ColumnMeta], list[list[Any]]]:
    """Convert a wide Prism-style table into tidy long format.

    ID columns (`SUBJECT`, `SUBUNIT`, `LABEL`, `FACTOR`, `GROUP`, `COVARIATE`,
    `OFFSET`, `TIME_OR_DOSE`) are preserved on every emitted row.
    Value columns (`VALUE`) are melted into `Condition` (and `Factor_1`, if
    grouped headers exist) + `Value`.

    When ``drop_empty_value_cols=True`` and multiple ``VALUE`` columns exist,
    completely blank template columns (100% ``None``) are omitted as long as at
    least one ``VALUE`` column contains data. Missing cells inside active
    columns are ALWAYS preserved unless ``drop_missing_values=True``.
    """
    # If table is already long-format (has GROUP/FACTOR + at most 1 VALUE column), pass through directly
    id_indices = [i for i, c in enumerate(table.columns) if c.role != ColumnRole.VALUE]
    val_indices = [i for i, c in enumerate(table.columns) if c.role == ColumnRole.VALUE]

    has_explicit_group = any(table.columns[i].role in (ColumnRole.GROUP, ColumnRole.FACTOR) for i in id_indices)
    if has_explicit_group and len(val_indices) <= 1:
        return list(table.columns), [list(r) for r in table.rows]

    if drop_empty_value_cols and len(val_indices) > 1:
        non_empty = [
            i
            for i in val_indices
            if any((i < len(r) and r[i] is not None) for r in table.rows)
        ]
        if non_empty:
            val_indices = non_empty

    has_group_headers = any(bool(table.columns[i].group_header.strip()) for i in val_indices)
    has_sub_headers = any(bool(table.columns[i].subgroup_header.strip()) for i in val_indices)

    out_cols: list[ColumnMeta] = [
        ColumnMeta(name="Row_ID", role=ColumnRole.LABEL, unit_level="row")
    ]
    for i in id_indices:
        c = table.columns[i]
        out_cols.append(ColumnMeta.from_dict(c.to_dict()))

    if has_group_headers:
        out_cols.append(ColumnMeta(name="Factor_Group", role=ColumnRole.FACTOR))
    if has_sub_headers:
        out_cols.append(ColumnMeta(name="Subgroup", role=ColumnRole.FACTOR))
    out_cols.append(ColumnMeta(name="Condition", role=ColumnRole.GROUP))
    out_cols.append(ColumnMeta(name="Value", role=ColumnRole.VALUE))

    out_rows: list[list[Any]] = []
    for r_idx, row in enumerate(table.rows):
        id_vals = [row[i] if i < len(row) else None for i in id_indices]
        for v_idx in val_indices:
            vc = table.columns[v_idx]
            val = row[v_idx] if v_idx < len(row) else None
            if drop_missing_values and val is None:
                continue
            emitted: list[Any] = [r_idx + 1, *id_vals]
            if has_group_headers:
                emitted.append(vc.group_header.strip() or vc.name)
            if has_sub_headers:
                emitted.append(vc.subgroup_header.strip() or vc.name)
            emitted.append(vc.name)
            emitted.append(val)
            out_rows.append(emitted)

    return out_cols, out_rows


def structured_to_spreadsheet(
    columns: list[ColumnMeta],
    rows: list[list[Any]],
    condition_col: str,
    value_col: str,
    row_key_cols: list[str] | None = None,
) -> tuple[list[ColumnMeta], list[list[Any]]]:
    """Pivot long structured data back to wide Spreadsheet view WITHOUT aggregation.

    If duplicate `(row_key, condition)` observations occur, an explicit
    `_Rep` index is appended rather than averaging values.
    """
    col_idx = {c.name: i for i, c in enumerate(columns)}
    if condition_col not in col_idx or value_col not in col_idx:
        raise ValueError(f"Missing required columns: {condition_col}, {value_col}")

    if row_key_cols is None:
        row_key_cols = [
            c.name
            for c in columns
            if c.name not in (condition_col, value_col)
            and c.role in (ColumnRole.SUBJECT, ColumnRole.SUBUNIT, ColumnRole.LABEL, ColumnRole.TIME_OR_DOSE)
        ]

    cond_i = col_idx[condition_col]
    val_i = col_idx[value_col]
    key_indices = [col_idx[k] for k in row_key_cols if k in col_idx]

    conditions: list[str] = []
    cond_seen: set[str] = set()
    # Map (base_key, rep_idx) -> (key_vals, {cond: val})
    occurrence_counter: Counter[tuple[tuple[Any, ...], str]] = Counter()
    buckets: dict[tuple[tuple[Any, ...], int], dict[str, Any]] = {}
    bucket_order: list[tuple[tuple[Any, ...], int]] = []
    has_duplicates = False

    for r in rows:
        cond_raw = r[cond_i] if cond_i < len(r) else None
        if cond_raw is None:
            continue
        cond = str(cond_raw)
        if cond not in cond_seen:
            cond_seen.add(cond)
            conditions.append(cond)
        key_vals = tuple(r[k] if k < len(r) else None for k in key_indices)
        rep_i = occurrence_counter[(key_vals, cond)]
        occurrence_counter[(key_vals, cond)] += 1
        if rep_i > 0:
            has_duplicates = True
        bkey = (key_vals, rep_i)
        if bkey not in buckets:
            buckets[bkey] = {}
            bucket_order.append(bkey)
        buckets[bkey][cond] = r[val_i] if val_i < len(r) else None

    out_cols: list[ColumnMeta] = [ColumnMeta.from_dict(columns[k].to_dict()) for k in key_indices]
    if has_duplicates:
        out_cols.append(ColumnMeta(name="_Rep", role=ColumnRole.LABEL))
    for cond in conditions:
        out_cols.append(ColumnMeta(name=cond, role=ColumnRole.VALUE))

    out_rows: list[list[Any]] = []
    for key_vals, rep_i in bucket_order:
        rec = list(key_vals)
        if has_duplicates:
            rec.append(rep_i + 1)
        data_map = buckets[(key_vals, rep_i)]
        for cond in conditions:
            rec.append(data_map.get(cond, None))
        out_rows.append(rec)

    return out_cols, out_rows


def detect_pseudoreplication(
    columns: list[ColumnMeta],
    rows: list[list[Any]],
    subject_col: str | None = None,
    subunit_col: str | None = None,
    condition_col: str | None = None,
) -> PseudoreplicationReport:
    """Detect multiple observations per biological unit (Animal / Donor / Patient).

    Never modifies or pools data — returns an explicit diagnostic report.
    """
    if subject_col is None:
        subj_matches = [c.name for c in columns if c.role == ColumnRole.SUBJECT]
        subject_col = subj_matches[0] if subj_matches else None
    if subunit_col is None:
        sub_matches = [c.name for c in columns if c.role == ColumnRole.SUBUNIT]
        subunit_col = sub_matches[0] if sub_matches else None

    if not subject_col:
        return PseudoreplicationReport(
            is_detected=False,
            subject_col=None,
            subunit_col=subunit_col,
            n_observations=len(rows),
            n_units=0,
            min_obs_per_unit=0,
            median_obs_per_unit=0.0,
            max_obs_per_unit=0,
            message="No biological unit column (Animal/Donor/Patient) assigned — unable to audit pseudoreplication.",
        )

    col_idx = {c.name: i for i, c in enumerate(columns)}
    if subject_col not in col_idx:
        return PseudoreplicationReport(
            is_detected=False,
            subject_col=subject_col,
            subunit_col=subunit_col,
            n_observations=len(rows),
            n_units=0,
            min_obs_per_unit=0,
            median_obs_per_unit=0.0,
            max_obs_per_unit=0,
            message=f"Biological unit column '{subject_col}' not found.",
        )

    si = col_idx[subject_col]
    ci = col_idx[condition_col] if condition_col and condition_col in col_idx else None

    counts_per_unit: Counter[str] = Counter()
    counts_per_unit_cond: Counter[tuple[str, str]] = Counter()
    for r in rows:
        u = r[si] if si < len(r) else None
        if u is None or str(u).strip() == "":
            continue
        uk = str(u).strip()
        counts_per_unit[uk] += 1
        if ci is not None:
            cv = r[ci] if ci < len(r) else None
            counts_per_unit_cond[(uk, "" if cv is None else str(cv))] += 1

    if not counts_per_unit:
        return PseudoreplicationReport(
            is_detected=False,
            subject_col=subject_col,
            subunit_col=subunit_col,
            n_observations=len(rows),
            n_units=0,
            min_obs_per_unit=0,
            median_obs_per_unit=0.0,
            max_obs_per_unit=0,
            message=f"Column '{subject_col}' contains no non-empty biological unit IDs.",
        )

    target_counts = list(counts_per_unit_cond.values()) if ci is not None else list(counts_per_unit.values())
    n_obs = sum(target_counts)
    n_units = len(counts_per_unit)
    min_o = min(target_counts)
    max_o = max(target_counts)
    med_o = float(statistics.median(target_counts))
    is_dup = max_o > 1

    if is_dup:
        scope = f"per ({subject_col}, {condition_col})" if ci is not None else f"per {subject_col}"
        msg = (
            f"PSEUDOREPLICATION RISK: {n_obs} observations across {n_units} biological units "
            f"(median {med_o:.1f}, max {max_o} replicates {scope}). "
            f"Use nested / linear mixed-effects modeling (e.g. (1|{subject_col})) or explicit biological-unit summary."
        )
    else:
        msg = f"1 observation per biological unit ({n_units} units, {n_obs} observations)."

    return PseudoreplicationReport(
        is_detected=is_dup,
        subject_col=subject_col,
        subunit_col=subunit_col,
        n_observations=n_obs,
        n_units=n_units,
        min_obs_per_unit=min_o,
        median_obs_per_unit=med_o,
        max_obs_per_unit=max_o,
        message=msg,
    )
