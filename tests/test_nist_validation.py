"""Independent numerical validation against official NIST StRD certified datasets.

Fixtures in tests/fixtures/nist/ were downloaded directly from https://www.itl.nist.gov/div898/strd/
No certified digits are invented — every value is read directly from the NIST `.dat` files.
"""

from __future__ import annotations

import math
import re
from pathlib import Path

from biostat_studio.core.models import AnalysisSpec, ColumnMeta, ColumnRole
from biostat_studio.core.provenance import canonical_table_sha256
from biostat_studio.workers.python_runner import run_python_analysis

NIST_DIR = Path(__file__).parent / "fixtures" / "nist"


def _parse_data_section(dat_path: Path) -> list[list[float]]:
    lines = dat_path.read_text(encoding="utf-8", errors="replace").splitlines()
    start = [i for i, ln in enumerate(lines) if ln.strip().startswith("Data:")][-1] + 1
    out: list[list[float]] = []
    for ln in lines[start:]:
        s = ln.strip()
        if not s:
            continue
        out.append([float(tok) for tok in s.split()])
    return out


def _parse_anova_certified(dat_path: Path) -> tuple[float, float, float, float, float]:
    txt = dat_path.read_text(encoding="utf-8", errors="replace")
    m_bet = re.search(r"Between\s+\w+\s+(\d+)\s+([0-9.E+\-]+)\s+([0-9.E+\-]+)\s+([0-9.E+\-]+)", txt)
    m_wit = re.search(r"Within\s+\w+\s+(\d+)\s+([0-9.E+\-]+)\s+([0-9.E+\-]+)", txt)
    m_rsq = re.search(r"Certified R-Squared\s+([0-9.E+\-]+)", txt)
    assert m_bet and m_wit and m_rsq, f"Failed to parse NIST header in {dat_path}"
    ss_bet = float(m_bet.group(2))
    f_stat = float(m_bet.group(4))
    ss_wit = float(m_wit.group(2))
    r2 = float(m_rsq.group(1))
    return ss_bet, ss_wit, f_stat, r2, float(m_bet.group(1))


def _run_py(method_id: str, engine_id: str, cols, rows, roles, opts=None):
    spec = AnalysisSpec(
        analysis_id="nist_val",
        project_id="nist",
        table_id="nist_tbl",
        name=method_id,
        method_id=method_id,
        engine_id=engine_id,
        role_mapping=roles,
        options=opts or {},
    )
    return run_python_analysis(spec, cols, rows, 1, canonical_table_sha256(cols, rows))


def test_nist_norris_linear_regression_certified() -> None:
    path = NIST_DIR / "Norris.dat"
    raw = _parse_data_section(path)
    # Norris columns: y, x
    cols = [ColumnMeta("x", ColumnRole.TIME_OR_DOSE), ColumnMeta("y", ColumnRole.VALUE)]
    rows = [[r[1], r[0]] for r in raw]

    txt = path.read_text(encoding="utf-8", errors="replace")
    b0_cert = float(re.search(r"^\s*B0\s+([+-]?\d[0-9.E+\-]*)", txt, re.M).group(1))
    b1_cert = float(re.search(r"^\s*B1\s+([+-]?\d[0-9.E+\-]*)", txt, re.M).group(1))
    r2_cert = float(re.search(r"R-Squared\s+([+-]?\d[0-9.E+\-]*)", txt).group(1))

    res = _run_py("nonlinear_regression", "python_scipy", cols, rows, {"x_col": "x", "y_col": "y"}, {"model_name": "linear"})
    assert res.status == "ok", res.error_message
    params = {r["param"]: r["estimate"] for r in res.summary_tables[0]["rows"]}

    assert math.isclose(params["intercept"], b0_cert, rel_tol=1e-9, abs_tol=1e-9)
    assert math.isclose(params["slope"], b1_cert, rel_tol=1e-11)
    assert math.isclose(res.metrics["r_squared"], r2_cert, rel_tol=1e-11)


def test_nist_sirstv_anova_certified() -> None:
    path = NIST_DIR / "SiRstv.dat"
    ss_bet, ss_wit, f_cert, r2_cert, df_bet = _parse_anova_certified(path)
    raw = _parse_data_section(path)
    cols = [ColumnMeta("Instrument", ColumnRole.GROUP), ColumnMeta("Resistance", ColumnRole.VALUE)]
    rows = [[f"G{int(r[0])}", r[1]] for r in raw]

    res = _run_py("one_way_anova", "python_statsmodels", cols, rows, {"group_col": "Instrument", "value_col": "Resistance"}, {"ss_type": 3})
    assert res.status == "ok", res.error_message
    terms = {r["term"]: r for r in res.metrics["anova_terms"]}
    grp = terms["C(_g, Sum)"]
    resid = terms["Residual"]

    assert grp["df"] == df_bet
    assert math.isclose(grp["sum_sq"], ss_bet, rel_tol=1e-6)
    assert math.isclose(resid["sum_sq"], ss_wit, rel_tol=1e-6)
    assert math.isclose(grp["F"], f_cert, rel_tol=1e-6)
    assert math.isclose(res.metrics["r_squared"], r2_cert, rel_tol=1e-6)


def test_nist_atmwtag_average_difficulty_anova_certified() -> None:
    # AtmWtAg has 7 constant leading digits (107.8681...) — catches catastrophic cancellation!
    path = NIST_DIR / "AtmWtAg.dat"
    ss_bet, ss_wit, f_cert, r2_cert, df_bet = _parse_anova_certified(path)
    raw = _parse_data_section(path)
    cols = [ColumnMeta("Instrument", ColumnRole.GROUP), ColumnMeta("AgWt", ColumnRole.VALUE)]
    rows = [[f"G{int(r[0])}", r[1]] for r in raw]

    res = _run_py("one_way_anova", "python_statsmodels", cols, rows, {"group_col": "Instrument", "value_col": "AgWt"}, {"ss_type": 3})
    assert res.status == "ok", res.error_message
    terms = {r["term"]: r for r in res.metrics["anova_terms"]}
    grp = terms["C(_g, Sum)"]
    resid = terms["Residual"]

    assert grp["df"] == df_bet
    assert math.isclose(grp["sum_sq"], ss_bet, rel_tol=1e-4)
    assert math.isclose(resid["sum_sq"], ss_wit, rel_tol=1e-4)
    assert math.isclose(grp["F"], f_cert, rel_tol=1e-4)
    assert math.isclose(res.metrics["r_squared"], r2_cert, rel_tol=1e-4)


def test_nist_smls01_anova_certified() -> None:
    path = NIST_DIR / "SmLs01.dat"
    ss_bet, ss_wit, f_cert, r2_cert, df_bet = _parse_anova_certified(path)
    raw = _parse_data_section(path)
    cols = [ColumnMeta("Grp", ColumnRole.GROUP), ColumnMeta("Val", ColumnRole.VALUE)]
    rows = [[f"G{int(r[0])}", r[1]] for r in raw]

    res = _run_py("one_way_anova", "python_statsmodels", cols, rows, {"group_col": "Grp", "value_col": "Val"}, {"ss_type": 3})
    assert res.status == "ok", res.error_message
    terms = {r["term"]: r for r in res.metrics["anova_terms"]}
    grp = terms["C(_g, Sum)"]

    assert grp["df"] == df_bet
    assert math.isclose(grp["sum_sq"], ss_bet, rel_tol=1e-7)
    assert math.isclose(grp["F"], f_cert, rel_tol=1e-7)
    assert math.isclose(res.metrics["r_squared"], r2_cert, rel_tol=1e-7)
