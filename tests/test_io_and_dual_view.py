"""Tests for Excel TSV/CSV/XLSX I/O, blank != 0 invariant, dual view, and pseudoreplication."""

from __future__ import annotations

from pathlib import Path

from biostat_studio.core.dual_view import (
    detect_pseudoreplication,
    spreadsheet_to_structured,
    structured_to_spreadsheet,
)
from biostat_studio.core.io_tabular import (
    export_tabular_file,
    import_tabular_file,
    parse_cell_value,
    parse_clipboard_tsv,
    serialize_clipboard_tsv,
    transpose_matrix,
)
from biostat_studio.core.models import ColumnMeta, ColumnRole, TableData, TableType
from biostat_studio.validation.reference_cases import (
    ca_sparks_count_demo,
    glp1r_fret_nested_demo,
    human_tats_nested_demo,
)


def test_missing_tokens_never_become_zero() -> None:
    for tok in ("", " ", "-", "–", "—", "NA", "N/A", "nan", "NaN", "null", "None", "#N/A"):
        assert parse_cell_value(tok) is None, f"Token {tok!r} must parse as None"
    assert parse_cell_value("0") == 0
    assert parse_cell_value("0.0") == 0.0
    assert parse_cell_value(0) == 0
    assert parse_cell_value(1.25) == 1.25
    assert parse_cell_value("M1_Cell3") == "M1_Cell3"


def test_clipboard_tsv_roundtrip_preserves_blanks_and_zeros() -> None:
    raw = "1.0\t\t0\n\t2.5\tNA\n3\t–\t4.2\n"
    mat = parse_clipboard_tsv(raw)
    assert mat == [
        [1.0, None, 0],
        [None, 2.5, None],
        [3, None, 4.2],
    ]
    tsv = serialize_clipboard_tsv(mat)
    assert "None" not in tsv
    assert "nan" not in tsv.lower()
    assert parse_clipboard_tsv(tsv) == mat


def test_csv_tsv_xlsx_import_export_roundtrip(tmp_path: Path) -> None:
    cols = [
        ColumnMeta("Animal", ColumnRole.SUBJECT),
        ColumnMeta("Count", ColumnRole.VALUE),
        ColumnMeta("Amp", ColumnRole.VALUE),
    ]
    rows = [["M1", 0, 1.25], ["M2", None, None], ["M3", 5, 0.0]]
    for ext in (".csv", ".tsv", ".xlsx"):
        p = tmp_path / f"sample{ext}"
        export_tabular_file(p, cols, rows)
        imp_cols, imp_rows = import_tabular_file(p, has_header=True)
        assert [c.name for c in imp_cols] == ["Animal", "Count", "Amp"]
        assert imp_rows == rows, f"Mismatch for {ext}: {imp_rows}"


def test_transpose_preserves_blanks() -> None:
    cols = [ColumnMeta("Control"), ColumnMeta("Drug")]
    rows = [[1.0, None], [0.0, 2.5]]
    tc, tr = transpose_matrix(cols, rows)
    assert len(tc) == 3
    assert tr[0] == ["Control", 1.0, 0.0]
    assert tr[1] == ["Drug", None, 2.5]


def test_dual_view_preserves_ids_and_grouped_headers() -> None:
    name, ttype, cols, rows, _ = glp1r_fret_nested_demo()
    tbl = TableData("t1", "p1", name, ttype, cols, rows)
    scols, srows = spreadsheet_to_structured(tbl, drop_missing_values=False)
    snames = [c.name for c in scols]
    assert "Animal" in snames and "Cell" in snames
    assert "Condition" in snames and "Value" in snames
    assert len(srows) == len(rows) * 2

    # Round-trip back to wide without aggregation
    wcols, wrows = structured_to_spreadsheet(scols, srows, "Condition", "Value", ["Animal", "Cell"])
    assert [c.name for c in wcols] == ["Animal", "Cell", "Baseline", "Exendin-4"]
    assert len(wrows) == len(rows)
    assert wrows[0] == ["M1", "C1", 1.00, 1.28]

    # Grouped headers become Factor_Group in structured view
    gcols = [
        ColumnMeta("Dose1", ColumnRole.VALUE, group_header="WT"),
        ColumnMeta("Dose2", ColumnRole.VALUE, group_header="KO"),
    ]
    gtbl = TableData("t2", "p1", "Grouped", TableType.GROUPED, gcols, [[1.0, 2.0]])
    sgc, sgr = spreadsheet_to_structured(gtbl)
    assert "Factor_Group" in [c.name for c in sgc]
    assert sgr[0][sgc.index(next(c for c in sgc if c.name == "Factor_Group"))] == "WT"


def test_structured_to_spreadsheet_never_aggregates_duplicates() -> None:
    cols = [
        ColumnMeta("Animal", ColumnRole.SUBJECT),
        ColumnMeta("Group", ColumnRole.GROUP),
        ColumnMeta("Value", ColumnRole.VALUE),
    ]
    rows = [["M1", "Control", 1.0], ["M1", "Control", 2.0]]
    wcols, wrows = structured_to_spreadsheet(cols, rows, "Group", "Value", ["Animal"])
    assert "_Rep" in [c.name for c in wcols]
    assert len(wrows) == 2


def test_pseudoreplication_detector_catches_nested_archetypes() -> None:
    name, ttype, cols, rows, _ = glp1r_fret_nested_demo()
    tbl = TableData("t1", "p1", name, ttype, cols, rows)
    scols, srows = spreadsheet_to_structured(tbl)
    rep = detect_pseudoreplication(scols, srows, "Animal", "Cell", "Condition")
    assert rep.is_detected is True
    assert rep.n_units == 4
    assert rep.max_obs_per_unit == 3

    _, _, ccols, crows, _ = ca_sparks_count_demo()
    crep = detect_pseudoreplication(ccols, crows, "Animal", None, "Group")
    assert crep.is_detected is True

    _, _, hcols, hrows, _ = human_tats_nested_demo()
    hrep = detect_pseudoreplication(hcols, hrows, "Donor", "Cell", "Region")
    assert hrep.is_detected is True
