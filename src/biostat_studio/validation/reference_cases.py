"""Seed demo tables covering the 4 real lab archetypes + Prism-style quickstart.

NOTE: Values here are explicitly synthetic demonstration fixtures for testing
and onboarding — never confused with experimental laboratory datasets.
"""

from __future__ import annotations

from typing import Any

from biostat_studio.core.models import ColumnMeta, ColumnRole, TableType


def ca_transient_demo() -> tuple[str, TableType, list[ColumnMeta], list[list[Any]], str]:
    """Quickstart wide table mirroring the BioStat Studio concept layout."""
    cols = [
        ColumnMeta(name="Control", role=ColumnRole.VALUE),
        ColumnMeta(name="Exendin-4", role=ColumnRole.VALUE),
        ColumnMeta(name="ISO", role=ColumnRole.VALUE),
    ]
    rows: list[list[Any]] = [
        [1.00, 1.28, 1.72],
        [0.94, 1.31, 1.68],
        [1.05, 1.25, 1.81],
        [0.97, 1.39, 1.65],
        [1.02, 1.34, 1.77],
        [0.99, None, 1.69],
    ]
    return "Ca²⁺ transients (demo)", TableType.COLUMN, cols, rows, "Synthetic demonstration values."


def glp1r_fret_nested_demo() -> tuple[str, TableType, list[ColumnMeta], list[list[Any]], str]:
    """Archetype 1: GLP-1R / FRET — paired Baseline vs Exendin-4, cells nested in mice."""
    cols = [
        ColumnMeta(name="Animal", role=ColumnRole.SUBJECT, unit_level="animal"),
        ColumnMeta(name="Cell", role=ColumnRole.SUBUNIT, unit_level="cell"),
        ColumnMeta(name="Baseline", role=ColumnRole.VALUE),
        ColumnMeta(name="Exendin-4", role=ColumnRole.VALUE),
    ]
    rows: list[list[Any]] = [
        ["M1", "C1", 1.00, 1.28],
        ["M1", "C2", 0.94, 1.31],
        ["M1", "C3", 1.06, 1.37],
        ["M2", "C4", 0.98, 1.22],
        ["M2", "C5", 1.03, 1.29],
        ["M2", "C6", 0.95, 1.25],
        ["M3", "C7", 1.01, 1.41],
        ["M3", "C8", 0.97, 1.35],
        ["M3", "C9", 1.04, 1.38],
        ["M4", "C10", 0.99, 1.26],
        ["M4", "C11", 0.92, 1.21],
        ["M4", "C12", 1.02, 1.30],
    ]
    return (
        "GLP-1R / FRET (nested demo)",
        TableType.REPEATED_MEASURES,
        cols,
        rows,
        "Synthetic demo: paired cells nested within 4 animals (pseudoreplication audit test).",
    )


def ca_sparks_count_demo() -> tuple[str, TableType, list[ColumnMeta], list[list[Any]], str]:
    """Archetype 2: Calcium sparks — count data with exposure offset (area * duration)."""
    cols = [
        ColumnMeta(name="Animal", role=ColumnRole.SUBJECT, unit_level="animal"),
        ColumnMeta(name="Group", role=ColumnRole.GROUP),
        ColumnMeta(name="Sparks", role=ColumnRole.VALUE),
        ColumnMeta(name="Exposure_100um_s", role=ColumnRole.OFFSET),
    ]
    rows: list[list[Any]] = [
        ["M1", "Control", 2, 1.0],
        ["M1", "Control", 0, 1.2],
        ["M1", "Control", 3, 1.5],
        ["M2", "Control", 1, 0.9],
        ["M2", "Control", 2, 1.1],
        ["M3", "ISO", 8, 1.0],
        ["M3", "ISO", 11, 1.3],
        ["M4", "ISO", 9, 1.1],
        ["M4", "ISO", 14, 1.4],
        ["M5", "ISO", 7, 0.9],
    ]
    return (
        "Ca sparks counts (demo)",
        TableType.NESTED,
        cols,
        rows,
        "Synthetic demo: count events with actual zero (row 2) and exposure offset.",
    )


def human_tats_nested_demo() -> tuple[str, TableType, list[ColumnMeta], list[list[Any]], str]:
    """Archetype 3: Human atrial TATS — hierarchical Donor -> Cell across regions."""
    cols = [
        ColumnMeta(name="Donor", role=ColumnRole.SUBJECT, unit_level="donor"),
        ColumnMeta(name="Cell", role=ColumnRole.SUBUNIT, unit_level="cell"),
        ColumnMeta(name="Region", role=ColumnRole.GROUP),
        ColumnMeta(name="TATS_Density", role=ColumnRole.VALUE),
    ]
    rows: list[list[Any]] = [
        ["D1", "C1", "LA", 0.31], ["D1", "C2", "LA", 0.34], ["D1", "C3", "RA", 0.28], ["D1", "C4", "CT", 0.38],
        ["D2", "C5", "LA", 0.29], ["D2", "C6", "LA", 0.32], ["D2", "C7", "RA", 0.26], ["D2", "C8", "CT", 0.36],
        ["D3", "C9", "LA", 0.35], ["D3", "C10", "LA", 0.33], ["D3", "C11", "RA", 0.30], ["D3", "C12", "CT", 0.41],
    ]
    return (
        "Human atrial TATS (demo)",
        TableType.NESTED,
        cols,
        rows,
        "Synthetic demo: hierarchical donor -> cell density across atrial regions.",
    )


def ct_motion_rm_demo() -> tuple[str, TableType, list[ColumnMeta], list[list[Any]], str]:
    """Archetype 4: CT atrial motion — repeated measures across patients and phases."""
    cols = [
        ColumnMeta(name="Patient", role=ColumnRole.SUBJECT, unit_level="patient"),
        ColumnMeta(name="Phase", role=ColumnRole.GROUP),
        ColumnMeta(name="Region", role=ColumnRole.FACTOR),
        ColumnMeta(name="Strain", role=ColumnRole.VALUE),
    ]
    rows: list[list[Any]] = [
        ["P1", "Reservoir", "Roof", 24.5], ["P1", "Conduit", "Roof", 14.2], ["P1", "Booster", "Roof", 10.3],
        ["P1", "Reservoir", "Posterior", 21.1], ["P1", "Conduit", "Posterior", 12.0], ["P1", "Booster", "Posterior", 9.1],
        ["P2", "Reservoir", "Roof", 26.8], ["P2", "Conduit", "Roof", 15.1], ["P2", "Booster", "Roof", 11.7],
        ["P2", "Reservoir", "Posterior", 23.2], ["P2", "Conduit", "Posterior", 13.4], ["P2", "Booster", "Posterior", 9.8],
        ["P3", "Reservoir", "Roof", 19.4], ["P3", "Conduit", "Roof", 10.8], ["P3", "Booster", "Roof", 8.6],
        ["P3", "Reservoir", "Posterior", 18.0], ["P3", "Conduit", "Posterior", 10.2], ["P3", "Booster", "Posterior", 7.8],
    ]
    return (
        "CT atrial motion (demo)",
        TableType.REPEATED_MEASURES,
        cols,
        rows,
        "Synthetic demo: repeated measurements across patients, phases, and regions.",
    )


def all_demo_tables() -> list[tuple[str, TableType, list[ColumnMeta], list[list[Any]], str]]:
    return [
        ca_transient_demo(),
        glp1r_fret_nested_demo(),
        ca_sparks_count_demo(),
        human_tats_nested_demo(),
        ct_motion_rm_demo(),
    ]
